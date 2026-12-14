"""GreenPT free web-search client tests: auth, request shape, and result formatting."""

from __future__ import annotations

import json

import httpx
import pytest
from gaia import config as gaia_config
from gaia import greenpt
from tau_coding.credentials import FileCredentialStore, credentials_path
from tau_coding.paths import TauPaths


def _mock_client(handler, monkeypatch) -> None:
    real_client = httpx.AsyncClient

    def make_client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(greenpt.httpx, "AsyncClient", make_client)


def test_greenpt_api_key_reads_environment_then_tau_store(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GREENPT_API_KEY", raising=False)
    previous = gaia_config.STATE_DIR
    gaia_config.with_state_dir(tmp_path)
    try:
        assert greenpt.greenpt_api_key() is None
        paths = TauPaths(home=tmp_path / "agent", agents_home=tmp_path / "agent" / "agents")
        FileCredentialStore(credentials_path(paths)).set("greenpt", "stored-key")
        assert greenpt.greenpt_api_key() == "stored-key"

        monkeypatch.setenv("GREENPT_API_KEY", "env-key")
        assert greenpt.greenpt_api_key() == "env-key"
    finally:
        gaia_config.with_state_dir(previous)


async def test_greenpt_web_search_posts_query_and_formats_results(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Ada Lovelace",
                        "link": "https://example.com/ada",
                        "snippet": "Mathematician and writer.",
                        "relevant_content": "She wrote the first algorithm.",
                    },
                    {
                        "title": "Unsafe link",
                        "link": "javascript:alert(1)",
                        "snippet": "This link should be dropped.",
                    },
                ],
            },
            request=request,
        )

    _mock_client(handler, monkeypatch)

    text = await greenpt.greenpt_web_search("ada lovelace", api_key="greenpt_sk_test")

    assert captured["url"] == "https://api.greenpt.ai/v1/tools/websearch"
    assert captured["auth"] == "Bearer greenpt_sk_test"
    payload = captured["payload"]
    assert payload["query"] == "ada lovelace"
    assert payload["count"] == greenpt.GREENPT_RESULT_COUNT
    assert payload["soft_deadline_ms"] == greenpt.GREENPT_SOFT_DEADLINE_MS
    assert "force_fetch" not in payload
    assert text.startswith("GreenPT web results")
    assert "https://example.com/ada" in text
    assert "She wrote the first algorithm." in text
    assert "javascript:" not in text


async def test_greenpt_web_search_returns_empty_for_no_results(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []}, request=request)

    _mock_client(handler, monkeypatch)

    assert await greenpt.greenpt_web_search("nothing", api_key="greenpt_sk_test") == ""


async def test_greenpt_web_search_bounds_count(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"results": []}, request=request)

    _mock_client(handler, monkeypatch)

    await greenpt.greenpt_web_search("ada", api_key="greenpt_sk_test", count=99)
    assert captured["payload"]["count"] == 20


async def test_greenpt_web_search_surfaces_auth_failure(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}}, request=request)

    _mock_client(handler, monkeypatch)

    with pytest.raises(greenpt.GreenPTWebError, match="rejected the API key"):
        await greenpt.greenpt_web_search("ada", api_key="bad-key")


async def test_greenpt_web_search_rejects_invalid_json(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json", request=request)

    _mock_client(handler, monkeypatch)

    with pytest.raises(greenpt.GreenPTWebError, match="invalid JSON"):
        await greenpt.greenpt_web_search("ada", api_key="greenpt_sk_test")


def test_greenpt_credentials_accept_the_us_provider_key(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GREENPT_API_KEY", raising=False)
    monkeypatch.delenv("GREENPT_BASE_URL", raising=False)
    previous = gaia_config.STATE_DIR
    gaia_config.with_state_dir(tmp_path)
    try:
        paths = TauPaths(home=tmp_path / "agent", agents_home=tmp_path / "agent" / "agents")
        FileCredentialStore(credentials_path(paths)).set("greenpt-us", "us-stored-key")

        # Search tools are hosted globally even when inference is regional.
        assert greenpt.greenpt_credentials() == ("us-stored-key", "https://api.greenpt.ai/v1")
        assert greenpt.greenpt_api_key() == "us-stored-key"
    finally:
        gaia_config.with_state_dir(previous)


async def test_greenpt_web_search_honors_base_url_override(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"results": []}, request=request)

    _mock_client(handler, monkeypatch)

    await greenpt.greenpt_web_search(
        "ada",
        api_key="greenpt_sk_test",
        base_url="http://127.0.0.1:9999/v1",
    )
    assert captured["url"] == "http://127.0.0.1:9999/v1/tools/websearch"
