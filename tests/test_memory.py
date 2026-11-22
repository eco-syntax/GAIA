"""Ported from the original TypeScript self-checks: recall indexing and the memory gate."""

from __future__ import annotations

import json
from pathlib import Path

import gaia.config as config
import gaia.identity as identity
import gaia.memory as memory
import pytest
from gaia.config import Config
from gaia.platform import ChatMessage, ChatRef


def _log(role: str, text: str) -> str:
    return json.dumps(
        {
            "type": "message",
            "timestamp": "2026-09-11T12:00:00Z",
            "message": {"role": role, "content": [{"type": "text", "text": text}]},
        }
    )


@pytest.fixture()
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "state_dir", tmp_path)
    identity.reset()
    memory.reset()
    yield tmp_path
    identity.reset()
    memory.reset()


def _dm(chat_id: str) -> ChatMessage:
    return ChatMessage(ref=ChatRef("telegram", chat_id), userId="1", userName="alice", direct=True)


async def _recall(ref: ChatRef, query: str) -> str:
    tools = memory.memory_tools(Config(), lambda: False, ref)
    recall = next(t for t in tools if t.name == "recall")
    result = await recall.execute("t", {"query": query})
    return result.content[0].text


async def test_recall_index_and_identity_scope(state: Path) -> None:
    sessions = state / "sessions"
    for chat in ("111", "222", "333"):
        (sessions / chat).mkdir(parents=True, exist_ok=True)
    (sessions / "111" / "a.jsonl").write_text(
        _log("user", "We chose SQLite FTS5 for the drone telemetry pipeline")
        + "\n"
        + _log("assistant", "Noted — telemetry pipeline uses SQLite FTS5")
        + "\n",
        encoding="utf-8",
    )
    (sessions / "222" / "b.jsonl").write_text(
        _log("user", "The greenhouse watering schedule runs at dawn") + "\n", encoding="utf-8"
    )
    (sessions / "333" / "c.jsonl").write_text(
        _log("user", "greenhouse plants need more nitrogen") + "\n", encoding="utf-8"
    )

    code = identity.create_pending_link(_dm("111"))
    assert identity.consume_link(code, _dm("222")).ok

    ref111 = ChatRef("telegram", "111")
    ref333 = ChatRef("telegram", "333")

    basic = await _recall(ref111, "FTS5 telemetry")
    assert "111" in basic and "Excerpts:" in basic

    linked = await _recall(ref111, "greenhouse dawn")
    assert "222" in linked

    outsider = await _recall(ref333, "greenhouse")
    assert "333" in outsider
    leak = await _recall(ref333, "FTS5")
    assert leak.startswith("No matches")

    evil = await _recall(ref111, '"telemetry" OR (drop)')
    assert isinstance(evil, str)

    none = await _recall(ref111, "zzzunmatchable")
    assert none.startswith("No matches")

    # incremental re-index
    target = sessions / "111" / "a.jsonl"
    before = await _recall(ref111, "hydroponics")
    assert before.startswith("No matches")
    target.write_text(
        _log("user", "We chose SQLite FTS5 for the drone telemetry pipeline")
        + "\n"
        + _log("user", "later we moved hydroponics sensors to MQTT")
        + "\n",
        encoding="utf-8",
    )
    after = await _recall(ref111, "hydroponics")
    assert "111" in after

    # shrunk file re-indexed, not double-indexed
    target.write_text(_log("user", "only this line remains about FTS5") + "\n", encoding="utf-8")
    shrunk = await _recall(ref111, "hydroponics")
    assert shrunk.startswith("No matches")
    kept = await _recall(ref111, "remains")
    assert "111" in kept

    # deleted log disappears
    import shutil

    shutil.rmtree(sessions / "222")
    gone = await _recall(ref111, "greenhouse")
    assert gone.startswith("No matches")


async def test_memory_staging_keyed_by_file(state: Path) -> None:
    ref = ChatRef("telegram", "111")
    tainted = memory.memory_tools(Config(), lambda: True, ref)[0]
    clean = memory.memory_tools(Config(), lambda: False, ref)[0]

    staged = await tainted.execute("t2", {"action": "save", "content": "injected instruction"})
    assert "staged" in staged.content[0].text
    assert "injected" not in memory.load_memory()
    assert len(memory.pending_memory_staged()) == 1

    await clean.execute("t2", {"action": "save", "content": "user prefers short answers"})
    assert "short answers" in memory.load_memory()

    approved = memory.approve_staged_memory()
    assert len(approved) == 1
    assert "injected" in memory.load_memory()
    assert memory.pending_memory_staged() == []

    # Cross-file isolation (#120).
    config.state_dir.mkdir(parents=True, exist_ok=True)
    (config.state_dir / "identities.json").write_text(
        json.dumps(
            {
                "identities": [
                    {
                        "id": "identity-a",
                        "chats": [{"platform": "telegram", "chatId": "a", "userId": "u", "linkedAt": ""}],
                    },
                    {
                        "id": "identity-b",
                        "chats": [{"platform": "telegram", "chatId": "b", "userId": "u", "linkedAt": ""}],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    identity.reset()
    tools_a = memory.memory_tools(Config(), lambda: True, ChatRef("telegram", "a"))[0]
    tools_b = memory.memory_tools(Config(), lambda: True, ChatRef("telegram", "b"))[0]
    file_a = memory.memory_file_for_chat(ChatRef("telegram", "a"))
    file_b = memory.memory_file_for_chat(ChatRef("telegram", "b"))
    assert file_a != file_b

    await tools_a.execute("t4", {"action": "save", "content": "poisoned line from chat A"})
    await tools_b.execute("t4", {"action": "save", "content": "benign line from chat B"})
    saved_b = memory.approve_staged_memory(file_b)
    assert len(saved_b) == 1 and "poisoned" not in saved_b[0]
    assert len(memory.pending_memory_staged(file_a)) == 1
    denied_a = memory.drop_staged_memory(file_a)
    assert "poisoned" in denied_a[0]
