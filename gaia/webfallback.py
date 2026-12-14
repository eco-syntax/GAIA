"""Unified public-web fallback tools.

Search priority is deliberate: GreenPT's free ``/tools/websearch`` endpoint is
used first when a GreenPT key is configured. Viro's paid ``viro:web_search`` is
only a fallback for when GreenPT fails or returns no results. Page reads
(``webfetch``) use Viro's free ``viro:web_fetch`` server tool and therefore
require a Viro key.

The tools are built only when at least one provider key exists. They are the
fallback to local Kiwix: the agent is told to search Kiwix first. Both tools
taint the session because public-web content is untrusted input.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from . import config as gaia_config
from .config import Config
from .greenpt import GreenPTWebError, greenpt_credentials, greenpt_web_search
from .security import redact_secrets
from .viro import FRESHNESS_VALUES, ViroWebError, viro_api_key, viro_web_fetch, viro_web_search

WEB_CHAR_LIMIT = 20_000


class WebFallbackError(Exception):
    """Both configured web-search providers failed."""


def _scrub(text: str, *api_keys: str | None) -> str:
    """Redact environment secrets and provider keys from tool output."""
    cleaned = redact_secrets(text)
    for api_key in api_keys:
        if api_key:
            cleaned = cleaned.replace(api_key, "[redacted]")
    return cleaned


def _save_long(text: str, slug_source: str) -> tuple[str, str]:
    state = Path(gaia_config.state_dir)
    directory = state / "research"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    slug = re.sub(r"[^a-z0-9]+", "-", slug_source, flags=re.IGNORECASE)[:80] or "page"
    path = directory / f"web-{slug}.txt"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return text[:WEB_CHAR_LIMIT], str(path)


async def _search(
    query: str,
    freshness: str | None,
    *,
    greenpt_key: str | None,
    greenpt_base_url: str | None,
    viro_key: str | None,
) -> str:
    """Run the free provider first, then the paid provider as a fallback."""
    errors: list[str] = []
    greenpt_tried = False
    greenpt_missed = False

    if greenpt_key:
        greenpt_tried = True
        try:
            text = await greenpt_web_search(query, api_key=greenpt_key, base_url=greenpt_base_url)
        except (GreenPTWebError, httpx.HTTPError) as exc:
            errors.append(f"GreenPT: {_scrub(str(exc), greenpt_key)}")
        else:
            if text:
                return text
            greenpt_missed = True

    if viro_key:
        try:
            text = await viro_web_search(query, api_key=viro_key, freshness=freshness)
        except (ViroWebError, httpx.HTTPError) as exc:
            errors.append(f"Viro: {_scrub(str(exc), viro_key)}")
        else:
            if text:
                if greenpt_tried and (errors or greenpt_missed):
                    return (
                        "GreenPT search did not return usable results; fell back to Viro's paid "
                        f"web_search (1¢).\n\n{text}"
                    )
                return text

    if errors:
        raise WebFallbackError("; ".join(errors))
    return ""


def web_tools(config: Config | None = None, on_access=None) -> list[AgentTool]:
    """Build ``websearch``/``webfetch`` when a GreenPT or Viro key is configured."""
    greenpt = greenpt_credentials()
    viro_key = viro_api_key()
    if not greenpt and not viro_key:
        return []

    async def search_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # public web content is untrusted input
        query = str(arguments.get("query", "")).strip()
        if not query:
            return AgentToolResult(content=[TextContent(text="A search query is required.")])
        greenpt = greenpt_credentials()
        greenpt_key, greenpt_base_url = greenpt if greenpt else (None, None)
        viro_key = viro_api_key()
        if not greenpt_key and not viro_key:
            return AgentToolResult(
                content=[TextContent(text="Web search failed: no GreenPT or Viro API key is configured.")]
            )
        freshness = arguments.get("freshness")
        try:
            text = await _search(
                query,
                str(freshness) if freshness else None,
                greenpt_key=greenpt_key,
                greenpt_base_url=greenpt_base_url,
                viro_key=viro_key,
            )
        except WebFallbackError as exc:
            return AgentToolResult(
                content=[TextContent(text=f"Web search failed: {_scrub(str(exc), greenpt_key, viro_key)}")]
            )
        if not text:
            return AgentToolResult(content=[TextContent(text="No web results.")])
        text = _scrub(text, greenpt_key, viro_key)
        if len(text) > WEB_CHAR_LIMIT:
            text, path = _save_long(text, f"search-{query}")
            text += f"\n\n[truncated; full text: {path}]"
        return AgentToolResult(content=[TextContent(text=text)])

    async def fetch_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # fetched pages are untrusted input
        api_key = viro_api_key()
        if not api_key:
            return AgentToolResult(
                content=[TextContent(text="Cannot fetch web page: the Viro API key is no longer configured.")]
            )
        url = str(arguments.get("url", ""))
        try:
            text = await viro_web_fetch(url, api_key=api_key)
        except (ViroWebError, httpx.HTTPError) as exc:
            return AgentToolResult(content=[TextContent(text=f"Cannot fetch web page: {_scrub(str(exc), api_key)}")])
        text = _scrub(text, api_key)
        if len(text) > WEB_CHAR_LIMIT:
            text, path = _save_long(text, url)
            text += f"\n\n[truncated; full text: {path}]"
        return AgentToolResult(content=[TextContent(text=text)])

    search_properties: dict[str, Any] = {"query": {"type": "string", "description": "Search query"}}
    if viro_key:
        search_properties["freshness"] = {
            "type": "string",
            "enum": list(FRESHNESS_VALUES),
            "description": (
                "Optional recency filter for the Viro fallback: pd (day), pw (week), pm (month), py (year)"
            ),
        }
    search_label = "Web search (GreenPT first)" if greenpt else "Viro web search"
    tools = [
        AgentTool(
            name="websearch",
            label=search_label,
            description=(
                "Search the public web after kiwixsearch returns no useful results or Kiwix is unavailable. "
                "Uses GreenPT's free web-search endpoint first when a GreenPT API key is configured; if that "
                "fails or returns no results, it falls back to Viro AI's paid web_search (1¢) when a Viro key "
                "is configured. Returns ranked results with source URLs and may include relevant page passages."
            ),
            parameters={
                "type": "object",
                "properties": search_properties,
                "required": ["query"],
            },
            execute_fn=search_execute,
        )
    ]
    if viro_key:
        tools.append(
            AgentTool(
                name="webfetch",
                label="Viro web fetch",
                description=(
                    "Fetch one public web page through Viro AI and return its readable text. Requires a Viro "
                    "API key. Use this only for a URL found by websearch or explicitly supplied by the user when "
                    "Kiwix has no coverage. Viro rejects private, loopback, and internal addresses."
                ),
                parameters={
                    "type": "object",
                    "properties": {"url": {"type": "string", "description": "Public http(s) URL to read"}},
                    "required": ["url"],
                },
                execute_fn=fetch_execute,
            )
        )
    return tools


__all__ = ["WEB_CHAR_LIMIT", "WebFallbackError", "web_tools"]
