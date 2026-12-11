"""Telegram transport: long-poll receive + send text/voice.

Ported from the original TypeScript gateway. No SDK dependency; plain Bot API over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

import httpx

from ..format import to_telegram_html
from ..net import DEFAULT_TIMEOUT, HttpError, deepest_cause, error_code, read_limited, retry, sleep
from ..platform import CallbackPress, ChatAttachment, ChatMessage, ChatRef, InlineButton, Platform
from ..web import MAX_BODY_BYTES

API = "https://api.telegram.org/bot"


async def _tg(token: str, method: str, body: dict, signal: asyncio.Event | None = None) -> object:
    async def once() -> object:
        async with httpx.AsyncClient(trust_env=True) as client:
            response = await client.post(
                f"{API}{token}/{method}",
                headers={"content-type": "application/json"},
                content=json.dumps(body),
                timeout=DEFAULT_TIMEOUT,
            )
        payload = response.json()
        if not payload.get("ok"):
            parameters = payload.get("parameters") or {}
            raise HttpError(
                f"telegram {method}: {payload.get('description')}",
                status=payload.get("error_code"),
                retry_after=parameters.get("retry_after"),
            )
        return payload.get("result")

    return await retry(f"telegram {method}", once, signal)


async def set_my_commands(token: str, commands: list[dict]) -> None:
    """Register the bot's slash-command menu. Cosmetic; ignore failures."""
    try:
        await _tg(token, "setMyCommands", {"commands": commands})
    except Exception as err:  # noqa: BLE001
        print(f"setMyCommands failed: {err}")


async def _get_file_bytes(token: str, file_id: str) -> bytes:
    async def once() -> bytes:
        file = await _tg(token, "getFile", {"file_id": file_id})
        file_path = (file or {}).get("file_path") if isinstance(file, dict) else None
        if not file_path:
            raise HttpError("telegram getFile: no file_path")
        async with httpx.AsyncClient(trust_env=True) as client:
            response = await client.get(
                f"https://api.telegram.org/file/bot{token}/{file_path}",
                timeout=DEFAULT_TIMEOUT,
            )
        if response.status_code < 200 or response.status_code >= 300:
            raise HttpError(f"telegram file download: {response.status_code}", status=response.status_code)
        buf, _ = await read_limited(response, MAX_BODY_BYTES)
        return buf

    return await retry("telegram file download", once)


def _collect_attachments(msg: dict) -> list[ChatAttachment]:
    out: list[ChatAttachment] = []
    document = msg.get("document")
    if document and document.get("file_id"):
        out.append(
            ChatAttachment(
                id=document["file_id"],
                name=document.get("file_name") or "document",
                mime=document.get("mime_type"),
                size=document.get("file_size"),
            )
        )
    photo = msg.get("photo")
    if photo:
        best = photo[-1]
        if best.get("file_id"):
            out.append(
                ChatAttachment(id=best["file_id"], name="photo.jpg", mime="image/jpeg", size=best.get("file_size"))
            )
    video = msg.get("video")
    if video and video.get("file_id"):
        out.append(
            ChatAttachment(
                id=video["file_id"],
                name=video.get("file_name") or "video.mp4",
                mime=video.get("mime_type"),
                size=video.get("file_size"),
            )
        )
    return out


class TelegramPlatform(Platform):
    id = "telegram"
    name = "Telegram"

    def __init__(self, token: str, allowed_chat_ids: list[str], allowed_user_ids: list[str]) -> None:
        self._token = token
        self._allowed = {str(x) for x in allowed_chat_ids}
        self._allowed_users = {str(x) for x in allowed_user_ids}

    async def poll(self, signal: asyncio.Event) -> AsyncIterator[ChatMessage]:
        if not self._allowed:
            raise RuntimeError("allowedChatIds is empty; refusing to poll Telegram")
        offset = 0
        started_at = int(time.time()) - 60
        seen: dict[str, bool] = {}

        def remember(key: str) -> bool:
            if key in seen:
                return False
            seen[key] = True
            if len(seen) > 500:
                seen.pop(next(iter(seen)))
            return True

        while not signal.is_set():
            try:
                updates = await _tg(
                    self._token,
                    "getUpdates",
                    {"offset": offset, "timeout": 50, "allowed_updates": ["message", "callback_query"]},
                    signal,
                )
            except Exception as err:  # noqa: BLE001
                if signal.is_set():
                    return
                print(f"telegram poll error: {err}")
                await sleep(3000, signal)
                continue
            for update in updates or []:
                offset = max(offset, update.get("update_id", 0) + 1)
                cq = update.get("callback_query")
                if cq:
                    chat = (cq.get("message") or {}).get("chat") or {}
                    chat_id = str(chat.get("id", cq.get("from", {}).get("id")))
                    if chat_id not in self._allowed:
                        continue
                    is_private = chat.get("type") == "private"
                    if (
                        not is_private
                        and self._allowed_users
                        and str(cq.get("from", {}).get("id")) not in self._allowed_users
                    ):
                        continue
                    if not is_private and not self._allowed_users:
                        continue
                    if not remember(f"cq:{cq.get('id')}"):
                        continue
                    message = cq.get("message") or {}
                    yield ChatMessage(
                        ref=ChatRef("telegram", chat_id),
                        userId=str(cq.get("from", {}).get("id")),
                        userName=cq.get("from", {}).get("first_name") or cq.get("from", {}).get("username"),
                        direct=is_private,
                        callback=CallbackPress(
                            id=cq.get("id", ""),
                            data=cq.get("data", ""),
                            messageId=str(message.get("message_id")) if message.get("message_id") is not None else None,
                        ),
                    )
                    continue
                msg = update.get("message")
                if not msg or not msg.get("from"):
                    continue
                attachments = _collect_attachments(msg)
                if not msg.get("text") and not msg.get("voice") and not attachments:
                    continue
                chat = msg.get("chat") or {}
                chat_id = str(chat.get("id"))
                if chat_id not in self._allowed:
                    continue
                if chat.get("type") != "private" and str(msg["from"].get("id")) not in self._allowed_users:
                    continue
                date = msg.get("date")
                if date is not None and date < started_at:
                    continue
                if msg.get("text"):
                    fingerprint_content = msg["text"]
                elif msg.get("voice"):
                    fingerprint_content = f"voice:{msg['voice']['file_id'][:20]}"
                else:
                    fingerprint_content = f"file:{','.join(a.id for a in attachments)[:40]}"
                if not remember(f"{chat_id}:{date}:{fingerprint_content}"):
                    continue
                yield ChatMessage(
                    ref=ChatRef("telegram", chat_id),
                    userId=str(msg["from"].get("id")),
                    userName=msg["from"].get("first_name") or msg["from"].get("username"),
                    text=msg.get("text"),
                    voiceFileId=(msg.get("voice") or {}).get("file_id"),
                    attachments=attachments,
                    direct=chat.get("type") == "private",
                )

    async def send_text(self, ref: ChatRef, text: str) -> str | None:
        last_id: str | None = None
        for chunk in self._chunks(text, 3800):
            result = await _tg(
                self._token,
                "sendMessage",
                {
                    "chat_id": int(ref.chatId),
                    "text": to_telegram_html(chunk),
                    "parse_mode": "HTML",
                    "link_preview_options": {"is_disabled": True},
                },
            )
            if isinstance(result, dict) and result.get("message_id") is not None:
                last_id = str(result["message_id"])
        return last_id

    async def send_voice(self, ref: ChatRef, data: bytes, mime: str) -> None:
        async def once() -> None:
            async with httpx.AsyncClient(trust_env=True) as client:
                response = await client.post(
                    f"{API}{self._token}/sendVoice",
                    data={"chat_id": str(ref.chatId)},
                    files={"voice": ("reply.ogg", data, "audio/ogg")},
                    timeout=DEFAULT_TIMEOUT,
                )
            payload = response.json()
            if not payload.get("ok"):
                raise HttpError(f"telegram sendVoice: {payload.get('description')}")

        await retry("telegram sendVoice", once)

    async def send_typing(self, ref: ChatRef) -> None:
        try:
            await _tg(self._token, "sendChatAction", {"chat_id": int(ref.chatId), "action": "typing"})
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    async def delete_message(self, ref: ChatRef, message_id: str) -> None:
        try:
            await _tg(self._token, "deleteMessage", {"chat_id": int(ref.chatId), "message_id": int(message_id)})
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    @property
    def supports_voice(self) -> bool:
        return True

    async def get_voice(self, file_id: str) -> bytes:
        return await _get_file_bytes(self._token, file_id)

    @property
    def supports_attachments(self) -> bool:
        return True

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        return await _get_file_bytes(self._token, att.id)

    @property
    def supports_menu(self) -> bool:
        return True

    async def send_menu(self, ref: ChatRef, text: str, rows: list[list[InlineButton]]) -> str | None:
        result = await _tg(
            self._token,
            "sendMessage",
            {
                "chat_id": int(ref.chatId),
                "text": to_telegram_html(text),
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
                "reply_markup": {"inline_keyboard": _rows_to_json(rows)},
            },
        )
        if isinstance(result, dict) and result.get("message_id") is not None:
            return str(result["message_id"])
        return None

    async def edit_menu(self, ref: ChatRef, message_id: str, text: str, rows: list[list[InlineButton]]) -> None:
        await _tg(
            self._token,
            "editMessageText",
            {
                "chat_id": int(ref.chatId),
                "message_id": int(message_id),
                "text": to_telegram_html(text),
                "parse_mode": "HTML",
                "reply_markup": {"inline_keyboard": _rows_to_json(rows)},
            },
        )

    async def answer_callback(self, callback_id: str, text: str | None = None) -> None:
        body: dict = {"callback_query_id": callback_id}
        if text:
            body["text"] = text
        await _tg(self._token, "answerCallbackQuery", body)

    @staticmethod
    def _chunks(text: str, size: int) -> list[str]:
        return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def _rows_to_json(rows: list[list[InlineButton]]) -> list[list[dict]]:
    out: list[list[dict]] = []
    for row in rows:
        converted = []
        for button in row:
            item: dict = {"text": button.text}
            if button.callback_data is not None:
                item["callback_data"] = button.callback_data
            if button.url is not None:
                item["url"] = button.url
            converted.append(item)
        out.append(converted)
    return out


def create_telegram_platform(
    token: str, allowed_chat_ids: list[str], allowed_user_ids: list[str] | None = None
) -> TelegramPlatform:
    return TelegramPlatform(token, allowed_chat_ids, allowed_user_ids or [])


__all__ = ["create_telegram_platform", "set_my_commands", "deepest_cause", "error_code"]
