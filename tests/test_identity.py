"""Ported from the original TypeScript self-check."""

from __future__ import annotations

import re

import pytest
from gaia import identity
from gaia.platform import ChatMessage, ChatRef


def _dm(platform: str, chat_id: str, user_id: str = "userA") -> ChatMessage:
    return ChatMessage(
        ref=ChatRef(platform=platform, chatId=chat_id),
        userId=user_id,
        userName="Alice",
        direct=True,
    )


@pytest.fixture(autouse=True)
def _clean_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(identity.config, "state_dir", tmp_path)
    identity.reset()
    yield
    identity.reset()


def test_full_identity_flow() -> None:
    tg_a = _dm("telegram", "111")
    tg_b = _dm("telegram", "222")
    discord = _dm("discord", "999")

    assert identity.identity_for_chat(tg_a.ref) is None
    assert "Not linked" in identity.whoami(tg_a.ref)

    code = identity.create_pending_link(tg_a)
    assert len(code) == 6 and re.match(r"^[A-Z2-9]{6}$", code)
    result = identity.consume_link(code, tg_b)
    assert result.ok
    id_a = identity.identity_for_chat(tg_a.ref)
    assert id_a is not None and id_a.id == identity.identity_for_chat(tg_b.ref).id

    # single use
    assert not identity.consume_link(code, tg_b).ok

    # cross-platform join
    result2 = identity.consume_link(identity.create_pending_link(tg_a), discord)
    assert result2.ok and result2.uid == identity.identity_for_chat(tg_a.ref).id

    scope = identity.recall_chat_scope(tg_a.ref)
    for key in ("telegram:111", "telegram:222", "discord:999", "222"):
        assert key in scope

    # outsider stays separate
    outsider = _dm("matrix", "!room:server", "mallory")
    result3 = identity.consume_link(identity.create_pending_link(outsider), _dm("matrix", "!other:server", "mallory"))
    assert result3.ok
    assert identity.identity_for_chat(tg_a.ref).id != identity.identity_for_chat(outsider.ref).id
    assert "matrix:!room:server" not in identity.recall_chat_scope(tg_a.ref)

    # redeeming in the generating chat is refused
    assert not identity.consume_link(identity.create_pending_link(tg_a), tg_a).ok

    # merging established identities is refused
    other_a = _dm("slack", "D1", "mallory")
    other_b = _dm("slack", "D2", "mallory")
    assert identity.consume_link(identity.create_pending_link(other_a), other_b).ok
    assert not identity.consume_link(identity.create_pending_link(tg_a), other_a).ok

    text = identity.whoami(tg_a.ref)
    assert "telegram chat 111" in text and "discord chat 999" in text
