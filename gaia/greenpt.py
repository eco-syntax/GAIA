"""GreenPT free web-search fallback.

GreenPT exposes ``POST /v1/tools/websearch`` as a standalone, free endpoint.
It returns ranked results with snippets and, when its two-tier pipeline fetches
pages, relevance-filtered ``relevant_content``. GAIA uses it before Viro's
paid ``viro:web_search`` server tool; the unified tools live in
:mod:`gaia.webfallback`.

A key comes from Tau's stored ``greenpt`` or ``greenpt-us`` credential, or
``GREENPT_API_KEY``. Search results are untrusted input and must taint the
session.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx
from tau_coding.credentials import FileCredentialStore, credentials_path
from tau_coding.paths import TauPaths

from . import config as gaia_config
from .net import MAX_BODY_BYTES, HttpError, read_limited
from .security import redact_secrets

GREENPT_BASE_URL = "https://api.greenpt.ai/v1"
GREENPT_CREDENTIALS = ("greenpt", "greenpt-us")
GREENPT_TIMEOUT = httpx.Timeout(45.0, connect=10.0)
GREENPT_RESULT_COUNT = 8
GREENPT_SOFT_DEADLINE_MS = 12_000
GREENPT_MAX_BODY_BYTES = 2 * MAX_BODY_BYTES


class GreenPTWebError(Exception):
    """GreenPT is unconfigured, unreachable, or returned an unusable response."""


def greenpt_credentials_path() -> Path:
    """Return Tau's credential store path inside GAIA's state directory."""
    home = Path(gaia_config.state_dir) / "agent"
    return credentials_path(TauPaths(home=home, agents_home=home / "agents"))


def _validated_base(value: str) -> str:
    value = value.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise GreenPTWebError(f"invalid GreenPT base URL: {value}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise GreenPTWebError(f"invalid GreenPT base URL: {value}")
    return value


def greenpt_base_url() -> str:
    """Resolve the default GreenPT API base URL (``GREENPT_BASE_URL`` overrides)."""
    return _validated_base(os.environ.get("GREENPT_BASE_URL") or GREENPT_BASE_URL)


def greenpt_credentials() -> tuple[str, str] | None:
    """Resolve a GreenPT key and the public tools API base URL.

    GreenPT's tools endpoints are globally hosted even when the key was saved
    under the ``greenpt-us`` inference provider, so both credentials use
    ``api.greenpt.ai`` unless ``GREENPT_BASE_URL`` overrides it for testing.
    """
    base_url = os.environ.get("GREENPT_BASE_URL") or GREENPT_BASE_URL
    from_env = os.environ.get("GREENPT_API_KEY", "").strip()
    if from_env:
        return from_env, base_url
    try:
        store = FileCredentialStore(greenpt_credentials_path())
        for credential in GREENPT_CREDENTIALS:
            api_key = store.get(credential)
            if api_key:
                return api_key, base_url
    except (OSError, ValueError):
        # A corrupt credential file must not stop GAIA from starting; it just
        # means the optional web fallback stays unavailable until repaired.
        return None
    return None


def greenpt_api_key() -> str | None:
    """Resolve just the GreenPT API key (environment or Tau's credential store)."""
    credentials = greenpt_credentials()
    return credentials[0] if credentials else None


def _scrub(text: str, api_key: str) -> str:
    return redact_secrets(text).replace(api_key, "[redacted]")


def _error_detail(body: bytes) -> str:
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body.decode("utf-8", "replace")[:300].strip()
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                return message[:300]
        if isinstance(error, str):
            return error[:300]
    return body.decode("utf-8", "replace")[:300].strip()


def _clean_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(char for char in value if char in "\n\t" or ord(char) >= 32)
    return text.strip()[:limit].strip()


def _result_link(value: object) -> str:
    if not isinstance(value, str):
        return ""
    link = value.strip()
    if not link or len(link) > 4096:
        return ""
    parsed = urlparse(link)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username or parsed.password or any(ord(char) < 32 for char in link):
        return ""
    return link


def format_search_results(payload: object) -> str:
    """Turn GreenPT's JSON response into bounded, URL-preserving text."""
    if not isinstance(payload, dict):
        raise GreenPTWebError("GreenPT returned an invalid JSON response")
    results = payload.get("results")
    if not isinstance(results, list):
        raise GreenPTWebError("GreenPT returned no results array")
    blocks: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        title = _clean_text(item.get("title"), 300) or "Untitled result"
        link = _result_link(item.get("link"))
        snippet = _clean_text(item.get("snippet"), 1500)
        relevant = _clean_text(item.get("relevant_content"), 6000)
        if not (link or snippet or relevant):
            continue
        lines = [f"{len(blocks) + 1}. {title}"]
        if link:
            lines.append(f"   {link}")
        if snippet:
            lines.append(f"   {snippet}")
        if relevant:
            lines.append(f"   Relevant content: {relevant}")
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "GreenPT web results\n\n" + "\n\n".join(blocks)


async def greenpt_web_search(
    query: str,
    *,
    api_key: str,
    base_url: str | None = None,
    count: int = GREENPT_RESULT_COUNT,
) -> str:
    """Search the public web through GreenPT's free web-search endpoint."""
    query = query.strip()[:2000]
    if not query:
        return ""
    count = max(1, min(20, count))
    base = _validated_base(base_url or os.environ.get("GREENPT_BASE_URL") or GREENPT_BASE_URL)
    payload = {
        "query": query,
        "count": count,
        "soft_deadline_ms": GREENPT_SOFT_DEADLINE_MS,
    }
    headers = {
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
        "user-agent": "GAIA GreenPT web fallback",
    }
    try:
        async with (
            httpx.AsyncClient(timeout=GREENPT_TIMEOUT, trust_env=True) as client,
            client.stream("POST", f"{base}/tools/websearch", headers=headers, json=payload) as response,
        ):
            body, truncated = await read_limited(response, GREENPT_MAX_BODY_BYTES)
            status = response.status_code
    except httpx.HTTPError as exc:
        raise GreenPTWebError(f"GreenPT is not reachable: {exc}") from exc
    except HttpError as exc:
        raise GreenPTWebError(f"GreenPT response was too large: {exc}") from exc
    if truncated:
        raise GreenPTWebError("GreenPT response exceeded the size limit")
    if status != 200:
        detail = _scrub(_error_detail(body), api_key)
        suffix = f": {detail}" if detail else ""
        if status in (401, 403):
            raise GreenPTWebError(f"GreenPT rejected the API key (HTTP {status}){suffix}")
        raise GreenPTWebError(f"GreenPT returned HTTP {status}{suffix}")
    try:
        decoded = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GreenPTWebError("GreenPT returned invalid JSON") from exc
    return format_search_results(decoded)


__all__ = [
    "GREENPT_BASE_URL",
    "GREENPT_MAX_BODY_BYTES",
    "GREENPT_CREDENTIALS",
    "GREENPT_RESULT_COUNT",
    "GREENPT_SOFT_DEADLINE_MS",
    "GreenPTWebError",
    "format_search_results",
    "greenpt_api_key",
    "greenpt_base_url",
    "greenpt_credentials",
    "greenpt_credentials_path",
    "greenpt_web_search",
]
