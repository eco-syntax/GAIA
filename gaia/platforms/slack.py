"""Slack transport: Socket Mode websocket (receive) + Web API (send).

Ported from the original TypeScript gateway. Requires a socket-mode app-level token (``xapp-…``)
to open the connection and a bot token (``xoxb-…``) to post. IM channels
(``"D…"``/``channel_type "im"``) count as 1:1 chats for /link.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx

from ..net import DEFAULT_TIMEOUT, HttpError, read_limited, request_json, retry, sleep
from ..platform import ChatAttachment, ChatMessage, ChatRef, MessageQueue, Platform
from ..web import MAX_BODY_BYTES

API = "https://slack.com/api"


class SlackPlatform(Platform):
    id = "slack"
    name = "Slack"

    def __init__(self, bot_token: str, app_token: str, allowed_chat_ids: list[str]) -> None:
        self._bot_token = bot_token
        self._app_token = app_token
        self._allowed = set(allowed_chat_ids)

    def _handle_message(self, event: dict, deliver) -> None:
        subtype = event.get("subtype")
        if subtype and subtype != "bot_message":
            return
        user = event.get("user")
        if not user:
            return
        channel = event.get("channel") or ""
        if not channel or channel not in self._allowed:
            return
        text = (event.get("text") or "").strip()
        attachments = [
            ChatAttachment(id=f["id"], name=f.get("name"), mime=f.get("mimetype"), size=f.get("size"))
            for f in (event.get("files") or [])
            if f.get("id")
        ]
        if not text and not attachments:
            return
        direct = event.get("channel_type") == "im" or (not event.get("channel_type") and channel.startswith("D"))
        deliver(
            ChatMessage(
                ref=ChatRef("slack", channel),
                userId=user,
                text=text,
                attachments=attachments,
                direct=direct,
            )
        )

    async def poll(self, signal: asyncio.Event) -> AsyncIterator[ChatMessage]:
        import websockets

        queue = MessageQueue()

        async def reader() -> None:
            while not signal.is_set():
                try:
                    response = await request_json(
                        f"{API}/apps.connections.open",
                        method="POST",
                        headers={"authorization": f"Bearer {self._app_token}"},
                        label="slack apps.connections.open",
                        signal=signal,
                    )
                    if not response.get("ok") or not response.get("url"):
                        raise RuntimeError(f"slack apps.connections.open: {response.get('error', 'no websocket url')}")
                    async with websockets.connect(response["url"]) as socket:
                        async for raw in socket:
                            data = json.loads(raw)
                            if data.get("type") == "events_api" and data.get("envelope_id"):
                                try:
                                    await socket.send(json.dumps({"envelope_id": data["envelope_id"], "payload": {}}))
                                except Exception:  # noqa: BLE001 - socket closed
                                    pass
                                payload = data.get("payload") or {}
                                event = payload.get("event") or {}
                                if payload.get("type") == "event_callback" and event.get("type") == "message":
                                    self._handle_message(event, queue.push)
                            elif data.get("type") == "disconnect":
                                break
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001
                    if signal.is_set():
                        return
                    print(f"slack socket error: {err}")
                await sleep(3000, signal)
            queue.push(None)

        reader_task = asyncio.ensure_future(reader())
        try:
            while not signal.is_set():
                message = await queue.next()
                if message is None:
                    return
                yield message
        finally:
            reader_task.cancel()

    async def send_text(self, ref: ChatRef, text: str) -> str | None:
        last_ts: str | None = None
        for chunk in _chunks(text, 3800):
            response = await request_json(
                f"{API}/chat.postMessage",
                method="POST",
                headers={"authorization": f"Bearer {self._bot_token}", "content-type": "application/json"},
                json_body={"channel": ref.chatId, "text": chunk},
                label="slack chat.postMessage",
            )
            if not response.get("ok"):
                raise RuntimeError(f"slack chat.postMessage: {response.get('error', 'failed')}")
            last_ts = response.get("ts")
        return last_ts

    async def send_typing(self, ref: ChatRef) -> None:
        return None  # Slack's API has no bot typing indicator

    async def delete_message(self, ref: ChatRef, message_id: str) -> None:
        try:
            await request_json(
                f"{API}/chat.delete",
                method="POST",
                headers={"authorization": f"Bearer {self._bot_token}", "content-type": "application/json"},
                json_body={"channel": ref.chatId, "ts": message_id},
                label="slack chat.delete",
            )
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    @property
    def supports_attachments(self) -> bool:
        return True

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        info = await request_json(
            f"{API}/files.info",
            method="POST",
            headers={"authorization": f"Bearer {self._bot_token}", "content-type": "application/json"},
            json_body={"file": att.id},
            label="slack files.info",
        )
        url = (info.get("file") or {}).get("url_private") if info.get("ok") else None
        if not url:
            raise RuntimeError(f"slack files.info: {info.get('error', 'no download url')}")

        async def once() -> bytes:
            async with httpx.AsyncClient(trust_env=True) as client:
                response = await client.get(
                    url, headers={"authorization": f"Bearer {self._bot_token}"}, timeout=DEFAULT_TIMEOUT
                )
            if response.status_code < 200 or response.status_code >= 300:
                raise HttpError(f"slack file download: {response.status_code}", status=response.status_code)
            buf, _ = await read_limited(response, MAX_BODY_BYTES)
            return buf

        return await retry("slack file download", once)


def _chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def create_slack_platform(bot_token: str, app_token: str, allowed_chat_ids: list[str]) -> SlackPlatform:
    return SlackPlatform(bot_token, app_token, allowed_chat_ids)


__all__ = ["create_slack_platform"]
