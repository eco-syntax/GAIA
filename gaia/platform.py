"""Shared chat-transport types.

Every platform (Telegram, Slack, Discord, Matrix) yields :class:`ChatMessage`
from its own long-poll/websocket loop and can send text (and optionally voice)
back to a chat. This is the Python port of the original TypeScript gateway plus the small
async FIFO used by the websocket transports.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ChatRef:
    """A chat on a platform."""

    platform: str
    chatId: str


def chat_key(ref: ChatRef) -> str:
    """``"telegram:123"`` — the namespaced key identifying a chat everywhere."""
    return f"{ref.platform}:{ref.chatId}"


@dataclass(slots=True)
class ChatAttachment:
    """A file attached to a message, with a platform-specific download key."""

    id: str
    name: str | None = None
    mime: str | None = None
    size: int | None = None
    url: str | None = None


@dataclass(slots=True)
class InlineButton:
    """One Telegram-style inline-keyboard button."""

    text: str
    callback_data: str | None = None
    url: str | None = None


@dataclass(slots=True)
class CallbackPress:
    """An inline-keyboard button press (Telegram's /model menu)."""

    id: str
    data: str
    messageId: str | None = None


@dataclass(slots=True)
class ChatMessage:
    """One inbound message from any platform."""

    ref: ChatRef
    userId: str
    userName: str | None = None
    text: str | None = None
    voiceFileId: str | None = None
    attachments: list[ChatAttachment] = field(default_factory=list)
    direct: bool = False
    callback: CallbackPress | None = None


class Platform:
    """Base class for a chat transport.

    Subclasses override the methods they support; the default implementations
    make optional capabilities explicit (and keep type-checkers honest).
    """

    id: str = "platform"
    name: str = "Platform"

    async def verify(self) -> None:
        """Startup credential check; raise to abort startup with a clear message."""
        return None

    def poll(self, signal: asyncio.Event) -> AsyncIterator[ChatMessage]:  # pragma: no cover
        raise NotImplementedError

    async def send_text(self, ref: ChatRef, text: str) -> str | None:
        raise NotImplementedError

    async def send_typing(self, ref: ChatRef) -> None:  # noqa: D401
        """Best-effort typing indicator; some platforms have none."""
        return None

    async def delete_message(self, ref: ChatRef, message_id: str) -> None:
        return None

    @property
    def supports_voice(self) -> bool:
        return False

    async def send_voice(self, ref: ChatRef, data: bytes, mime: str) -> None:
        raise NotImplementedError

    async def get_voice(self, file_id: str) -> bytes:
        raise NotImplementedError

    @property
    def supports_attachments(self) -> bool:
        return False

    async def get_attachment(self, att: ChatAttachment) -> bytes:
        raise NotImplementedError

    @property
    def supports_menu(self) -> bool:
        return False

    async def send_menu(self, ref: ChatRef, text: str, rows: list[list[InlineButton]]) -> str | None:
        raise NotImplementedError

    async def edit_menu(self, ref: ChatRef, message_id: str, text: str, rows: list[list[InlineButton]]) -> None:
        raise NotImplementedError

    async def answer_callback(self, callback_id: str, text: str | None = None) -> None:
        return None


def chunk_text(text: str, max_len: int) -> list[str]:
    """Split long text into sendable chunks (platforms cap message length)."""
    chunks = [text[i : i + max_len] for i in range(0, len(text), max_len)]
    return chunks or [""]


class MessageQueue:
    """Async FIFO used by websocket transports to hand events to the poll
    generator across reconnects. ``None`` signals "closed"."""

    def __init__(self) -> None:
        self._buffer: list[ChatMessage | None] = []
        self._waiters: list[asyncio.Future[ChatMessage | None]] = []

    def push(self, msg: ChatMessage | None) -> None:
        if self._waiters:
            future = self._waiters.pop(0)
            if not future.done():
                future.set_result(msg)
        elif msg is not None:
            self._buffer.append(msg)

    async def next(self) -> ChatMessage | None:
        if self._buffer:
            return self._buffer.pop(0)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[ChatMessage | None] = loop.create_future()
        self._waiters.append(future)
        return await future


__all__ = [
    "ChatRef",
    "chat_key",
    "ChatAttachment",
    "InlineButton",
    "CallbackPress",
    "ChatMessage",
    "Platform",
    "chunk_text",
    "MessageQueue",
]
