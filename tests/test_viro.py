"""Viro AI provider-client tests: credential discovery, server tools, and URL guards."""

from __future__ import annotations

import json

import httpx
import pytest
from gaia import config as gaia_config
from gaia import viro
from tau_coding.credentials import FileCredentialStore, credentials_path
from tau_coding.paths import TauPaths


def _mock_client(handler, monkeypatch) -> None:
    real_client = httpx.AsyncClient

    def make_client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(viro.httpx, "AsyncClient", make_client)


def _completion(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def test_viro_api_key_reads_environment_then_tau_store(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("VIRO_API_KEY", raising=False)
    previous = gaia_config.STATE_DIR
    gaia_config.with_state_dir(tmp_path)
    try:
        assert viro.viro_api_key() is None
        paths = TauPaths(home=tmp_path / "agent", agents_home=tmp_path / "agent" / "agents")
        FileCredentialStore(credentials_path(paths)).set("viro", "stored-key")
        assert viro.viro_api_key() == "stored-key"

        monkeypatch.setenv("VIRO_API_KEY", "env-key")
        assert viro.viro_api_key() == "env-key"
    finally:
        gaia_config.with_state_dir(previous)


async def test_viro_web_search_declares_server_tools_and_returns_text(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200, json=_completion("1. Ada Lovelace — https://example.com/ada\nMathematician."), request=request
        )

    _mock_client(handler, monkeypatch)

    text = await viro.viro_web_search("ada lovelace", api_key="viro_sk_test", freshness="pw")

    assert text.startswith("1. Ada Lovelace")
    assert captured["url"] == "https://api.viro.app/v1/chat/completions"
    assert captured["auth"] == "Bearer viro_sk_test"
    payload = captured["payload"]
    assert payload["model"] == viro.VIRO_WEB_MODEL
    assert payload["stream"] is False
    assert payload["tools"] == [
        {"type": "viro:web_search"},
        {"type": "viro:web_fetch"},
    ]
    assert "past week" in payload["messages"][1]["content"]


async def test_viro_web_fetch_declares_only_fetch_and_passes_url(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json=_completion("Ada was a mathematician."), request=request)

    _mock_client(handler, monkeypatch)

    text = await viro.viro_web_fetch("https://example.com/ada", api_key="viro_sk_test")

    assert text == "Ada was a mathematician."
    payload = captured["payload"]
    assert payload["tools"] == [{"type": "viro:web_fetch"}]
    assert "https://example.com/ada" in payload["messages"][1]["content"]


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://127.0.0.1/admin",
        "http://[::1]/admin",
        "https://user:pass@example.com/page",
        "http://service.internal/page",
    ],
)
async def test_viro_web_fetch_rejects_non_public_urls(url: str) -> None:
    with pytest.raises(viro.ViroWebError):
        await viro.viro_web_fetch(url, api_key="viro_sk_test")


async def test_viro_web_search_surfaces_auth_failure(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}}, request=request)

    _mock_client(handler, monkeypatch)

    with pytest.raises(viro.ViroWebError, match="rejected the API key"):
        await viro.viro_web_search("ada", api_key="bad-key")
