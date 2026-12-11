"""Matrix transport: client-server API over plain HTTP (long-poll sync).

Ported from the original TypeScript gateway. Rooms are filtered by the allow-list; a room with
exactly two joined members (the bot + one user) counts as a 1:1 DM for /link.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from urllib.parse import quote

import httpx

from ..net import DEFAULT_TIMEOUT, HttpError, read_limited, request_json, retry, sleep
from ..platform import ChatAttachment, ChatMessage, ChatRef, Platform
from ..web import MAX_BODY_BYTES

_FILE_MSGTYPES = {"m.file", "m.image", "m.video", "m.audio"}


class MatrixPlatform(Platform):
    id = "matrix"
    name = "Matrix"

    def __init__(self, homeserver: str, user_id: str, access_token: str, allowed_room_ids: list[str]) -> None:
        self._base = homeserver.rstrip("/")
        self._user_id = user_id
        self._token = access_token
        self._allowed = set(allowed_room_ids)
        self._headers = {"authorization": f"Bearer {access_token}"}

    async def verify(self) -> None:
        try:
            whoami = await request_json(
                f"{self._base}/_matrix/client/v3/account/whoami",
                headers=self._headers,
                label="matrix whoami",
            )
        except HttpError as err:
            if err.status in (401, 403):
                raise RuntimeError(
                    f"matrix access token rejected by {self._base} (HTTP {err.status}) — the token in the "
                    "config is invalid or expired. Log into a Matrix client as the bot account and copy a "
                    "fresh token (Element → Settings → Help & About → Access Token)."
                ) from err
            raise
        if whoami.get("user_id") != self._user_id:
            raise RuntimeError(
                f"matrix access token belongs to {whoami.get('user_id') or 'an unknown user'}, but the config "
                f"says the bot is {self._user_id} — the token was created for a different account than matrixUserId."
            )

    async def poll(self, signal: asyncio.Event) -> AsyncIterator[ChatMessage]:
        since: str | None = None
        seen: dict[str, bool] = {}
        while not signal.is_set():
            try:
                query = f"&since={quote(since)}" if since else ""
                sync = await request_json(
                    f"{self._base}/_matrix/client/v3/sync?timeout=30000{query}",
                    headers=self._headers,
                    label="matrix sync",
                    signal=signal,
                )
            except Exception as err:  # noqa: BLE001
                if signal.is_set():
                    return
                print(f"matrix sync error: {err}")
                await sleep(3000, signal)
                continue
            since = sync.get("next_batch")
            rooms = (sync.get("rooms") or {}).get("join") or {}
            for room_id, room in rooms.items():
                if room_id not in self._allowed:
                    continue
                direct = (room.get("summary") or {}).get("joined_member_count") == 2
                for event in (room.get("timeline") or {}).get("events") or []:
                    if event.get("type") != "m.room.message":
                        continue
                    if not event.get("event_id") or not event.get("sender"):
                        continue
                    if event["sender"] == self._user_id:
                        continue
                    if event["event_id"] in seen:
                        continue
                    seen[event["event_id"]] = True
                    if len(seen) > 1000:
                        seen.pop(next(iter(seen)))
                    content = event.get("content") or {}
                    msgtype = content.get("msgtype")
                    is_file = msgtype in _FILE_MSGTYPES
                    if msgtype not in ("m.text", "m.notice") and not is_file:
                        continue
                    text = (content.get("body") or "").strip()
                    attachments: list[ChatAttachment] = []
                    if is_file and content.get("url"):
                        info = content.get("info") or {}
                        attachments.append(
                            ChatAttachment(
                                id=content["url"],
                                name=text or "attachment",
                                mime=info.get("mimetype"),
                                size=info.get("size"),
                            )
                        )
                    if not text and not attachments:
                        continue
                    yield ChatMessage(
                        ref=ChatRef("matrix", room_id),
                        userId=event["sender"],
                        text=text,
                        attachments=attachments,
                        direct=direct,
                    )

    async def send_text(self, ref: ChatRef, text: str) -> str | None:
        last_id: str | None = None
        for txn, chunk in enumerate(_chunks(text, 3800)):
            txn_id = f"gaia{int(time.time() * 1000)}{txn}"
            result = await request_json(
                f"{self._base}/_matrix/client/v3/rooms/{quote(ref.chatId)}/send/m.room.message/{quote(txn_id)}",
                method="PUT",
                headers=self._headers,
                json_body={"msgtype": "m.text", "body": chunk},
                label="matrix sendMessage",
            )
            last_id = result.get("event_id") if isinstance(result, dict) else None
        return last_id

    async def send_typing(self, ref: ChatRef) -> None:
        try:
            await request_json(
                f"{self._base}/_matrix/client/v3/rooms/{quote(ref.chatId)}/typing/{quote(self._user_id)}",
                method="PUT",
                headers=self._headers,
                json_body={"typing": True, "timeout": 5000},
                label="matrix typing",
            )
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    async def delete_message(self, ref: ChatRef, message_id: str) -> None:
        try:
            await request_json(
                f"{self._base}/_matrix/client/v3/rooms/{quote(ref.chatId)}/redact/{quote(message_id)}/{quote(f'gaia{int(time.time())}')}",
                method="POST",
                headers=self._headers,
                json_body={},
                label="matrix redact",
            )
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    @property
    def supports_attachments(self) -> bool:
        return True

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        # mxc://server/mediaId → download through the configured homeserver.
        if not att.id.startswith("mxc://"):
            raise RuntimeError(f"matrix attachment: malformed media uri {att.id}")
        remainder = att.id[len("mxc://") :]
        server, _, media_id = remainder.partition("/")
        if not server or not media_id:
            raise RuntimeError(f"matrix attachment: malformed media uri {att.id}")

        async def once() -> bytes:
            async with httpx.AsyncClient(trust_env=True) as client:
                response = await client.get(
                    f"{self._base}/_matrix/client/v3/media/download/{quote(server)}/{quote(media_id)}",
                    headers=self._headers,
                    timeout=DEFAULT_TIMEOUT,
                )
            if response.status_code < 200 or response.status_code >= 300:
                raise HttpError(f"matrix file download: {response.status_code}", status=response.status_code)
            buf, _ = await read_limited(response, MAX_BODY_BYTES)
            return buf

        return await retry("matrix file download", once)


def _chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def create_matrix_platform(
    homeserver: str, user_id: str, access_token: str, allowed_room_ids: list[str]
) -> MatrixPlatform:
    return MatrixPlatform(homeserver, user_id, access_token, allowed_room_ids)


__all__ = ["create_matrix_platform"]
