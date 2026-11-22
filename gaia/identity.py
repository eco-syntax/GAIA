"""Identity bridging across chat platforms.

Ported from the original TypeScript gateway. A user proves they are the same authorized
user on every chat platform with a two-step code flow (no passwords in plain
text):

1. In a 1:1 DM: ``/link`` → the gateway shows a one-time code.
2. In the other 1:1 DM you want to join: ``/link <code>``.

Identities scope memory + recall: linked chats share one memory file and recall
only searches those chats' logs. Linking is restricted to 1:1 DMs (enforced by
the command layer). Codes are single-use and expire after 10 minutes.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import config
from .platform import ChatMessage, ChatRef, chat_key

LINK_CODE_TTL_MS = 10 * 60 * 1000
# 32 chars — 256 % 32 === 0, so secrets.randbelow is perfectly uniform.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 6
MAX_PENDING = 50


@dataclass
class LinkedChat:
    platform: str
    chatId: str
    userId: str
    name: str | None = None
    linkedAt: str = ""

    def ref(self) -> ChatRef:
        return ChatRef(platform=self.platform, chatId=self.chatId)


@dataclass
class Identity:
    id: str
    chats: list[LinkedChat] = field(default_factory=list)


@dataclass
class PendingLink:
    code: str
    origin: LinkedChat
    expiresAt: int


_identities: list[Identity] = []
_pending: list[PendingLink] = []
_loaded = False


def _file() -> Path:
    return Path(config.state_dir) / "identities.json"


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        raw = json.loads(_file().read_text("utf-8"))
        identities = raw.get("identities") if isinstance(raw, dict) else None
        if isinstance(identities, list):
            _identities.clear()
            for item in identities:
                chats = [
                    LinkedChat(
                        platform=c.get("platform", ""),
                        chatId=str(c.get("chatId", "")),
                        userId=str(c.get("userId", "")),
                        name=c.get("name"),
                        linkedAt=c.get("linkedAt", ""),
                    )
                    for c in (item.get("chats") or [])
                ]
                _identities.append(Identity(id=item.get("id", ""), chats=chats))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        _identities.clear()


def _persist() -> None:
    config.ensure_state_dir()
    path = _file()
    payload = {
        "identities": [
            {
                "id": identity.id,
                "chats": [
                    {
                        "platform": c.platform,
                        "chatId": c.chatId,
                        "userId": c.userId,
                        **({"name": c.name} if c.name else {}),
                        "linkedAt": c.linkedAt,
                    }
                    for c in identity.chats
                ],
            }
            for identity in _identities
        ]
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _to_linked_chat(msg: ChatMessage) -> LinkedChat:
    return LinkedChat(
        platform=msg.ref.platform,
        chatId=msg.ref.chatId,
        userId=msg.userId,
        name=msg.userName,
        linkedAt=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    )


def identity_for_chat(ref: ChatRef) -> Identity | None:
    _ensure_loaded()
    key = chat_key(ref)
    for identity in _identities:
        if any(chat_key(c.ref()) == key for c in identity.chats):
            return identity
    return None


def identity_id_for_chat(ref: ChatRef) -> str | None:
    identity = identity_for_chat(ref)
    return identity.id if identity else None


def recall_chat_scope(ref: ChatRef) -> list[str]:
    """All chat keys (namespaced + legacy bare ids) that belong to ref's identity."""
    identity = identity_for_chat(ref)
    chats = identity.chats if identity else [LinkedChat(ref.platform, ref.chatId, "")]
    keys: list[str] = []
    for chat in chats:
        for key in (chat_key(chat.ref()), chat.chatId):
            if key not in keys:
                keys.append(key)
    return keys


def _random_code() -> str:
    return "".join(CODE_ALPHABET[secrets.randbelow(len(CODE_ALPHABET))] for _ in range(CODE_LENGTH))


def create_pending_link(msg: ChatMessage) -> str:
    """Generate a one-time link code for the given chat (reusing an unexpired one)."""
    _ensure_loaded()
    now = _now_ms()
    _pending[:] = [p for p in _pending if p.expiresAt > now]
    key = chat_key(msg.ref)
    origin = _to_linked_chat(msg)
    for pending in _pending:
        if chat_key(pending.origin.ref()) == key:
            pending.expiresAt = now + LINK_CODE_TTL_MS
            pending.origin = origin
            return pending.code
    code = _random_code()
    _pending.append(PendingLink(code=code, origin=origin, expiresAt=now + LINK_CODE_TTL_MS))
    if len(_pending) > MAX_PENDING:
        _pending.pop(0)
    return code


@dataclass
class LinkResult:
    ok: bool
    uid: str | None = None
    error: str | None = None


def consume_link(code: str, msg: ChatMessage) -> LinkResult:
    """Redeem a code in another 1:1 DM. Single-use; refuses to merge identities."""
    _ensure_loaded()
    now = _now_ms()
    index = next((i for i, p in enumerate(_pending) if p.code == code and p.expiresAt > now), -1)
    if index == -1:
        return LinkResult(False, error="invalid or expired code — run /link in the chat you want to join from")
    pending = _pending.pop(index)  # single use
    origin_ref = pending.origin.ref()
    if chat_key(origin_ref) == chat_key(msg.ref):
        return LinkResult(False, error="that code was generated in this chat — use it in the chat you want to link")
    id_a = identity_for_chat(origin_ref)
    id_b = identity_for_chat(msg.ref)
    if id_a and id_b and id_a.id != id_b.id:
        return LinkResult(False, error="both chats are already linked to different identities — refusing to merge")
    joined = _to_linked_chat(msg)
    target = id_a or id_b
    if target:
        if not any(chat_key(c.ref()) == chat_key(origin_ref) for c in target.chats):
            target.chats.append(pending.origin)
        if not any(chat_key(c.ref()) == chat_key(msg.ref) for c in target.chats):
            target.chats.append(joined)
        _persist()
        return LinkResult(True, uid=target.id)
    uid = f"u{len(_identities) + 1}"
    _identities.append(Identity(id=uid, chats=[pending.origin, joined]))
    _persist()
    return LinkResult(True, uid=uid)


def whoami(ref: ChatRef) -> str:
    _ensure_loaded()
    identity = identity_for_chat(ref)
    if not identity:
        return (
            "Not linked to an identity. Run /link here to get a code, then /link <code> in the chat "
            "you want to join (or the other way round). Linking works only in 1:1 DMs."
        )
    lines = "\n".join(f"- {c.platform} chat {c.chatId}{f' ({c.name})' if c.name else ''}" for c in identity.chats)
    return f"Linked identity {identity.id}:\n{lines}\n\nThese chats share memory and recall."


def reset() -> None:
    """Clear in-memory identity state (tests)."""
    global _loaded
    _identities.clear()
    _pending.clear()
    _loaded = False


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


__all__ = [
    "Identity",
    "LinkedChat",
    "LinkResult",
    "identity_for_chat",
    "identity_id_for_chat",
    "recall_chat_scope",
    "create_pending_link",
    "consume_link",
    "whoami",
    "reset",
]
