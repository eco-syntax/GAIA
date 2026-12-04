"""Tau integration smoke tests: GAIA's tools run inside a real CodingSession."""

from __future__ import annotations

import gaia.agent as agent
import gaia.config as config
from gaia.config import Config, ModelSpec
from gaia.platform import ChatRef
from tau_agent.messages import AssistantMessage, CustomMessage, TextContent
from tau_agent.provider_events import AssistantDoneEvent, AssistantStartEvent
from tau_agent.session import InMemorySessionStorage
from tau_ai import FakeProvider
from tau_coding.session import CodingSession, CodingSessionConfig


def _stream(text: str):
    return [
        AssistantStartEvent(partial=AssistantMessage(model="fake")),
        AssistantDoneEvent(
            reason="stop",
            message=AssistantMessage(content=[TextContent(text=text)], stop_reason="stop"),
        ),
    ]


async def test_gaia_tools_run_in_tau_session(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "state_dir", tmp_path)
    config_obj = Config()
    ref = ChatRef("telegram", "1")
    tainted = {"v": False}

    tools = agent._chat_tools(config_obj, ref, tmp_path, lambda: tainted.__setitem__("v", True))
    names = {tool.name for tool in tools}
    assert {
        "websearch",
        "fetchpage",
        "read",
        "memory",
        "recall",
        "bash",
        "schedule",
        "open_attachment",
        "write_plan",
    } <= names

    session = await CodingSession.load(
        CodingSessionConfig(
            provider=FakeProvider([_stream("hello from tau")]),
            model="fake",
            storage=InMemorySessionStorage(),
            cwd=tmp_path,
            system="test system",
            tools=tools,
            provider_name="fake",
            trust_default="allow",
            thinking_level="off",
            skills_enabled=False,
            extensions_enabled=False,
        )
    )
    try:
        session.queue_steering_message("Current long-term memory:\n- test", custom_type="memory")
        async for _event in session.prompt("hi"):
            pass
        outcome = agent.turn_outcome(session, 0)
        assert outcome.text == "hello from tau"
        assert any(isinstance(message, CustomMessage) for message in session.messages)
    finally:
        await session.aclose()


def test_local_provider_alias_resolution() -> None:
    from tau_coding.provider_config import load_provider_settings

    settings = load_provider_settings()
    resolved = agent._resolve_spec(settings, ModelSpec(provider="llama.cpp", id="qwen3-8b"))
    assert resolved is not None
    assert resolved.provider_config.name == "llama.cpp"
    assert resolved.model == "qwen3-8b"
    assert resolved.provider_config.base_url.endswith("/v1")
    # llama.cpp is owned by Tau's built-in extension, so the dynamic route is tried first.
    assert resolved.dynamic is True


async def test_build_session_prefers_builtin_then_falls_back(monkeypatch) -> None:
    from pathlib import Path

    from tau_coding.provider_config import load_provider_settings

    settings = load_provider_settings()
    resolved = agent._resolve_spec(settings, ModelSpec(provider="llama.cpp", id="qwen3-8b"))
    assert resolved is not None and resolved.dynamic

    calls = []

    class _FakeSession:
        pass

    class _FakeCodingSession:
        @classmethod
        async def load(cls, session_config):
            calls.append(session_config)
            if session_config.provider is None:  # the dynamic (built-in) attempt
                raise RuntimeError("no dynamic provider")
            return _FakeSession()

    monkeypatch.setattr(agent, "CodingSession", _FakeCodingSession)
    monkeypatch.setattr(agent, "create_model_provider", lambda *_a, **_k: object())

    session = await agent._build_session(
        Config(),
        resolved,
        settings,
        system="s",
        tools=[],
        cwd=Path("/tmp"),
        storage=object(),
    )
    assert isinstance(session, _FakeSession)
    assert [c.provider is None for c in calls] == [True, False]
    assert resolved.warning is not None and "direct" in resolved.warning


async def test_build_session_local_fallback_keeps_thinking_off(tmp_path, monkeypatch) -> None:
    """Regression: a local provider without thinking modes must not crash session creation.

    ``thinking_level_override`` is validated strictly by Tau and raises for
    models with no thinking levels, so GAIA must set only ``thinking_level``.
    """
    monkeypatch.setenv("LLAMA_BASE_URL", "http://127.0.0.1:1")
    from tau_agent.session import InMemorySessionStorage
    from tau_coding.provider_config import load_provider_settings

    settings = load_provider_settings()
    resolved = agent._resolve_spec(settings, ModelSpec(provider="llama.cpp", id="qwen3-8b"))
    assert resolved is not None
    session = await agent._build_session(
        Config(),
        resolved,
        settings,
        system="s",
        tools=[],
        cwd=tmp_path,
        storage=InMemorySessionStorage(),
    )
    try:
        assert session.provider_name == "llama.cpp"
        assert session.model == "qwen3-8b"
        assert session.thinking_level == "off"
    finally:
        await session.aclose()


def test_config_toml_roundtrip(tmp_path) -> None:
    from gaia import config as gaia_config

    prev = gaia_config.STATE_DIR
    gaia_config.with_state_dir(tmp_path)
    try:
        (tmp_path / "config.toml").write_text(
            'matrixHomeserver = "https://matrix.org"\n'
            'matrixUserId = "@gaia-bot:matrix.org"\n'
            'matrixAccessToken = "tok"\n'
            'allowedMatrixRoomIds = ["!room:matrix.org"]\n\n'
            "[model]\n"
            'provider = "llama.cpp"\n'
            'id = "Qwen3.5-9B-Q4_K_M"\n',
            encoding="utf-8",
        )
        cfg = gaia_config.load_config()
        assert cfg.matrixUserId == "@gaia-bot:matrix.org"
        assert cfg.allowedMatrixRoomIds == ["!room:matrix.org"]
        assert cfg.model == ModelSpec(provider="llama.cpp", id="Qwen3.5-9B-Q4_K_M")

        gaia_config.set_model(cfg, ModelSpec(provider="lmstudio", id="unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS"))
        reloaded = gaia_config.load_config()
        assert reloaded.model == ModelSpec(provider="lmstudio", id="unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS")
        assert reloaded.matrixUserId == "@gaia-bot:matrix.org"
    finally:
        gaia_config.with_state_dir(prev)
