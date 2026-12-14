"""Unified web-fallback tests: GreenPT priority, Viro fallback, taint, and limits."""

from __future__ import annotations

import gaia.agent as agent
from gaia import webfallback
from gaia.config import Config
from gaia.greenpt import GreenPTWebError
from gaia.platform import ChatRef
from gaia.viro import ViroWebError


def _tool(tools, name: str):
    return next(tool for tool in tools if tool.name == name)


def test_web_tools_require_a_key(monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    assert webfallback.web_tools(Config()) == []


def test_greenpt_only_exposes_search_not_fetch(monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)

    tools = webfallback.web_tools(Config())

    assert [tool.name for tool in tools] == ["websearch"]


def test_viro_only_exposes_search_and_fetch(monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")

    tools = webfallback.web_tools(Config())

    assert [tool.name for tool in tools] == ["websearch", "webfetch"]


async def test_greenpt_is_preferred_when_both_keys_exist(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []
    seen_base: dict[str, str | None] = {}

    async def fake_greenpt(query: str, *, api_key: str, base_url=None) -> str:
        calls.append(("greenpt", query))
        seen_base["url"] = base_url
        return "GreenPT results with https://example.com/ada"

    async def fake_viro(query: str, *, api_key: str, freshness=None) -> str:
        calls.append(("viro", query))
        return "Viro results"

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")
    monkeypatch.setattr(webfallback, "greenpt_web_search", fake_greenpt)
    monkeypatch.setattr(webfallback, "viro_web_search", fake_viro)

    tainted = {"v": False}
    search = _tool(webfallback.web_tools(Config(), lambda: tainted.__setitem__("v", True)), "websearch")
    result = await search.execute_fn("call", {"query": "ada"})

    assert "GreenPT results" in result.content[0].text
    assert calls == [("greenpt", "ada")]
    assert seen_base["url"] == "https://api.greenpt.ai/v1"
    assert tainted["v"]


async def test_viro_search_is_used_when_greenpt_fails(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_greenpt(query: str, *, api_key: str, base_url=None) -> str:
        calls.append("greenpt")
        raise GreenPTWebError("greenpt is down")

    async def fake_viro(query: str, *, api_key: str, freshness=None) -> str:
        calls.append("viro")
        return "Viro results with https://example.com/viro"

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")
    monkeypatch.setattr(webfallback, "greenpt_web_search", fake_greenpt)
    monkeypatch.setattr(webfallback, "viro_web_search", fake_viro)

    search = _tool(webfallback.web_tools(Config()), "websearch")
    result = await search.execute_fn("call", {"query": "ada", "freshness": "pw"})

    text = result.content[0].text
    assert calls == ["greenpt", "viro"]
    assert "fell back to Viro's paid web_search (1¢)" in text
    assert "Viro results" in text


async def test_viro_only_search_does_not_call_greenpt(monkeypatch) -> None:
    async def fail_greenpt(*_args, **_kwargs) -> str:
        raise AssertionError("GreenPT must not be called")

    async def fake_viro(query: str, *, api_key: str, freshness=None) -> str:
        return "Viro results"

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")
    monkeypatch.setattr(webfallback, "greenpt_web_search", fail_greenpt)
    monkeypatch.setattr(webfallback, "viro_web_search", fake_viro)

    search = _tool(webfallback.web_tools(Config()), "websearch")
    result = await search.execute_fn("call", {"query": "ada"})

    assert "Viro results" in result.content[0].text


async def test_web_search_failure_is_returned_as_text(monkeypatch) -> None:
    async def fail_greenpt(*_args, **_kwargs) -> str:
        raise GreenPTWebError("greenpt exploded")

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    monkeypatch.setattr(webfallback, "greenpt_web_search", fail_greenpt)

    search = _tool(webfallback.web_tools(Config()), "websearch")
    result = await search.execute_fn("call", {"query": "ada"})

    assert "Web search failed" in result.content[0].text
    assert "GreenPT: greenpt exploded" in result.content[0].text


async def test_search_taints_and_saves_long_output(monkeypatch, tmp_path) -> None:
    async def fake_greenpt(query: str, *, api_key: str, base_url=None) -> str:
        return "page " * 5000

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    monkeypatch.setattr(webfallback, "greenpt_web_search", fake_greenpt)
    monkeypatch.setattr(webfallback.gaia_config, "state_dir", tmp_path)

    tainted = {"v": False}
    search = _tool(webfallback.web_tools(Config(), lambda: tainted.__setitem__("v", True)), "websearch")
    result = await search.execute_fn("call", {"query": "ada"})

    assert tainted["v"]
    assert "[truncated; full text:" in result.content[0].text
    files = list((tmp_path / "research").glob("web-*.txt"))
    assert files and files[0].stat().st_mode & 0o777 == 0o600


async def test_tool_output_redacts_provider_key(monkeypatch) -> None:
    async def fake_greenpt(query: str, *, api_key: str, base_url=None) -> str:
        return f"provider echoed {api_key}"

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    monkeypatch.setattr(webfallback, "greenpt_web_search", fake_greenpt)

    search = _tool(webfallback.web_tools(Config()), "websearch")
    result = await search.execute_fn("call", {"query": "ada"})

    assert "greenpt-key" not in result.content[0].text
    assert "[redacted]" in result.content[0].text


async def test_removed_keys_disable_search_after_build(monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")
    search = _tool(webfallback.web_tools(Config()), "websearch")

    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    result = await search.execute_fn("call", {"query": "ada"})

    assert "no GreenPT or Viro API key is configured" in result.content[0].text


async def test_webfetch_requires_a_viro_key(monkeypatch) -> None:
    async def fail_fetch(*_args, **_kwargs) -> str:
        raise ViroWebError("must not be called")

    monkeypatch.setattr(webfallback, "viro_web_fetch", fail_fetch)
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    # Fetch exists only when the Viro key existed at build time; simulate removal.
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")
    tools = webfallback.web_tools(Config())
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)
    fetch = _tool(tools, "webfetch")

    result = await fetch.execute_fn("call", {"url": "https://example.com"})

    assert "Viro API key is no longer configured" in result.content[0].text


def test_chat_tools_include_web_fallback_with_greenpt_key(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: ("greenpt-key", "https://api.greenpt.ai/v1"))
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: None)

    tools = agent._chat_tools(Config(), ChatRef("telegram", "1"), tmp_path, lambda: None)
    names = {tool.name for tool in tools}

    assert {"kiwixsearch", "kiwixread", "websearch"} <= names
    assert "webfetch" not in names


def test_chat_tools_include_webfetch_with_viro_key(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(webfallback, "greenpt_credentials", lambda: None)
    monkeypatch.setattr(webfallback, "viro_api_key", lambda: "viro-key")

    tools = agent._chat_tools(Config(), ChatRef("telegram", "1"), tmp_path, lambda: None)
    names = {tool.name for tool in tools}

    assert {"kiwixsearch", "kiwixread", "websearch", "webfetch"} <= names
