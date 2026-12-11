"""Discord transport: gateway websocket (receive) + REST (send).

Ported from the original TypeScript gateway. Intents: GUILD_MESSAGES + DIRECT_MESSAGES +
MESSAGE_CONTENT. Channels are filtered by the allow-list; channel type 1 (DM)
counts as a 1:1 chat for /link.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx

from ..net import DEFAULT_TIMEOUT, HttpError, read_limited, request_json, retry, sleep
from ..platform import ChatAttachment, ChatMessage, ChatRef, MessageQueue, Platform
from ..web import MAX_BODY_BYTES

API = "https://discord.com/api/v10"
INTENTS = (1 << 9) | (1 << 12) | (1 << 15)


class DiscordPlatform(Platform):
    id = "discord"
    name = "Discord"

    def __init__(self, token: str, allowed_channel_ids: list[str]) -> None:
        self._token = token
        self._allowed = set(allowed_channel_ids)
        self._bot_id: str | None = None

    def _handle_message(self, data: dict, deliver) -> None:
        author = data.get("author") or {}
        if not author or author.get("bot"):
            return
        if data.get("type") != 0:
            return
        channel_id = data.get("channel_id")
        if channel_id not in self._allowed:
            return
        text = (data.get("content") or "").strip()
        attachments = [
            ChatAttachment(
                id=a["id"],
                name=a.get("filename"),
                mime=a.get("content_type"),
                size=a.get("size"),
                url=a.get("url"),
            )
            for a in (data.get("attachments") or [])
            if a.get("id") and a.get("url")
        ]
        if not text and not attachments:
            return
        deliver(
            ChatMessage(
                ref=ChatRef("discord", channel_id),
                userId=author.get("id"),
                userName=author.get("username"),
                text=text,
                attachments=attachments,
                direct=data.get("channel_type") == 1,
            )
        )

    async def _gateway(self, url: str, signal: asyncio.Event, queue: MessageQueue) -> None:
        import websockets

        async with websockets.connect(f"{url}/?v=10&encoding=json", max_size=None) as socket:
            sequence = 0
            heartbeat_task: asyncio.Task | None = None

            async def heartbeat(interval: float) -> None:
                while True:
                    await asyncio.sleep(interval)
                    try:
                        await socket.send(json.dumps({"op": 1, "d": sequence}))
                    except Exception:  # noqa: BLE001 - socket closed
                        return

            try:
                async for raw in socket:
                    payload = json.loads(raw)
                    op = payload.get("op")
                    if op == 10:
                        interval = ((payload.get("d") or {}).get("heartbeat_interval") or 41250) / 1000
                        await socket.send(
                            json.dumps(
                                {
                                    "op": 2,
                                    "d": {
                                        "token": self._token,
                                        "intents": INTENTS,
                                        "properties": {"os": "linux", "browser": "gaia", "device": "gaia"},
                                    },
                                }
                            )
                        )
                        heartbeat_task = asyncio.ensure_future(heartbeat(interval))
                    elif op == 0:
                        if payload.get("s") is not None:
                            sequence = payload["s"]
                        if payload.get("t") == "READY":
                            self._bot_id = ((payload.get("d") or {}).get("user") or {}).get("id")
                        elif payload.get("t") == "MESSAGE_CREATE":
                            self._handle_message(payload.get("d") or {}, queue.push)
                    elif op == 1:
                        await socket.send(json.dumps({"op": 1, "d": sequence}))
                    elif op in (7, 9):
                        break
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()

    async def poll(self, signal: asyncio.Event) -> AsyncIterator[ChatMessage]:
        queue = MessageQueue()

        async def reader() -> None:
            while not signal.is_set():
                try:
                    response = await request_json(f"{API}/gateway", label="discord gateway", signal=signal)
                    await self._gateway(response["url"], signal, queue)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001
                    if signal.is_set():
                        return
                    print(f"discord gateway error: {err}")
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
        last_id: str | None = None
        for chunk in _chunks(text, 2000):
            response = await request_json(
                f"{API}/channels/{ref.chatId}/messages",
                method="POST",
                headers={"authorization": f"Bot {self._token}", "content-type": "application/json"},
                json_body={"content": chunk},
                label="discord sendMessage",
            )
            last_id = response.get("id") if isinstance(response, dict) else None
        return last_id

    async def send_typing(self, ref: ChatRef) -> None:
        try:
            await request_json(
                f"{API}/channels/{ref.chatId}/typing",
                method="POST",
                headers={"authorization": f"Bot {self._token}"},
                label="discord typing",
            )
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    async def delete_message(self, ref: ChatRef, message_id: str) -> None:
        try:
            await request_json(
                f"{API}/channels/{ref.chatId}/messages/{message_id}",
                method="DELETE",
                headers={"authorization": f"Bot {self._token}"},
                label="discord deleteMessage",
            )
        except Exception:  # noqa: BLE001 - cosmetic
            pass

    @property
    def supports_attachments(self) -> bool:
        return True

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        if not att.url:
            raise RuntimeError("discord attachment: no download url")

        async def once() -> bytes:
            async with httpx.AsyncClient(trust_env=True) as client:
                response = await client.get(
                    att.url, headers={"authorization": f"Bot {self._token}"}, timeout=DEFAULT_TIMEOUT
                )
            if response.status_code < 200 or response.status_code >= 300:
                raise HttpError(f"discord file download: {response.status_code}", status=response.status_code)
            buf, _ = await read_limited(response, MAX_BODY_BYTES)
            return buf

        return await retry("discord file download", once)


def _chunks(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


def create_discord_platform(token: str, allowed_channel_ids: list[str]) -> DiscordPlatform:
    return DiscordPlatform(token, allowed_channel_ids)


__all__ = ["create_discord_platform"]
