"""Hermes-style web search + fetch tools.

Ported from the original TypeScript gateway. Search uses the DuckDuckGo HTML endpoint (no API
key); fetch does a readability-ish HTML-to-text. Both are deliberately crude and
bounded — they exist to feed a model a compact result, not to be a browser.

SSRF guard: only allow http(s) to public hosts. DNS is resolved and every
answer must be a public address; redirects are followed manually so each hop is
re-validated.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from .config import ensure_state_dir, state_dir
from .net import DEFAULT_TIMEOUT, read_limited
from .security import redact_secrets

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
FETCH_CHAR_LIMIT = 20_000
MAX_BODY_BYTES = 512 * 1024
MAX_REDIRECTS = 5


def research_dir() -> Path:
    """Where truncated fetchpage results are saved so the model can read them."""
    return Path(state_dir) / "research"


def _is_public(ip: str) -> bool:
    """True only for a globally routable address; parse failures fail closed.

    IPv4-mapped and 6to4 IPv6 literals embed an IPv4 address and must be judged
    by it (``::ffff:127.0.0.1`` and ``2002:7f00:1::`` are loopback).
    """
    bare = ip.strip("[]")
    try:
        address = ipaddress.ip_address(bare)
    except ValueError:
        return False
    for embedded in (getattr(address, "ipv4_mapped", None), getattr(address, "sixtofour", None)):
        if embedded is not None:
            return bool(embedded.is_global)
    return bool(address.is_global)


def is_private_address(ip: str) -> bool:
    """Exported for tests: whether an address must be blocked."""
    return not _is_public(ip)


def _resolve(hostname: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"could not resolve host {hostname}") from exc
    return [info[4][0] for info in infos]


def _assert_public_hostname(hostname: str) -> None:
    bare = hostname.strip("[]")
    try:
        ipaddress.ip_address(bare)
    except ValueError:
        pass
    else:
        if not _is_public(bare):
            raise ValueError(f"blocked non-public address {bare}")
        return
    addresses = _resolve(hostname)
    if not addresses:
        raise ValueError(f"could not resolve host {hostname}")
    for address in addresses:
        if not _is_public(address):
            raise ValueError(f"host {hostname} resolves to non-public address {address}")


def assert_safe_url(raw: str) -> str:
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"blocked scheme {parsed.scheme or raw}")
    if not parsed.hostname:
        raise ValueError(f"invalid URL: {raw}")
    _assert_public_hostname(parsed.hostname)
    return raw


class BlockedRedirect(Exception):
    """Raised when too many redirects are followed."""


def safe_fetch(url: str) -> tuple[httpx.Response, str]:
    """Fetch ``url`` following redirects manually, re-validating each hop.

    Returns ``(response, final_url)``. The caller must close the response.
    """
    current = assert_safe_url(url)
    for hop in range(MAX_REDIRECTS + 1):
        response = httpx.get(
            current,
            headers={"user-agent": UA},
            follow_redirects=False,
            timeout=DEFAULT_TIMEOUT,
            trust_env=True,
        )
        location = response.headers.get("location")
        is_redirect = 300 <= response.status_code < 400 and location
        if not is_redirect:
            return response, current
        response.close()
        if hop == MAX_REDIRECTS:
            break
        current = assert_safe_url(urljoin(current, location))
    raise BlockedRedirect(f"too many redirects fetching {url}")


def html_to_text(html: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>", "", html, flags=re.IGNORECASE)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<nav[\s\S]*?</nav>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<footer[\s\S]*?</footer>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    replacements = {
        "&nbsp;": " ",
        "&amp;": "&",
        "&lt;": "<",
        "&gt;": ">",
        "&quot;": '"',
        "&#39;": "'",
    }
    for needle, replacement in replacements.items():
        text = text.replace(needle, replacement)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class SearchResult:
    __slots__ = ("title", "url", "snippet")

    def __init__(self, title: str, url: str, snippet: str) -> None:
        self.title = title
        self.url = url
        self.snippet = snippet


def web_search(query: str) -> list[SearchResult]:
    response = httpx.post(
        "https://html.duckduckgo.com/html/",
        headers={"content-type": "application/x-www-form-urlencoded", "user-agent": UA},
        data={"q": query},
        timeout=DEFAULT_TIMEOUT,
        trust_env=True,
        follow_redirects=True,
    )
    body = response.content
    html = body.decode("utf-8", "replace")
    urls: list[str] = []
    titles: list[str] = []
    link_re = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>')
    for match in link_re.finditer(html):
        if len(urls) >= 8:
            break
        raw = match.group(1)
        # DDG wraps target URLs in a redirect: //duckduckgo.com/l/?uddg=<encoded>&...
        parsed = urlparse(f"https:{raw}")
        uddg = parse_qs(parsed.query).get("uddg", [None])[0]
        urls.append(unquote(uddg) if uddg else raw)
        titles.append(html_to_text(match.group(2)))
    snippets: list[str] = []
    snippet_re = re.compile(r'class="result__snippet"[^>]*>([\s\S]*?)</a>')
    for match in snippet_re.finditer(html):
        if len(snippets) >= 8:
            break
        snippets.append(html_to_text(match.group(1)))
    return [
        SearchResult(titles[i] if i < len(titles) else "", url, snippets[i] if i < len(snippets) else "")
        for i, url in enumerate(urls)
    ]


def web_tools(on_access=None) -> list[AgentTool]:
    """Build the ``websearch`` and ``fetchpage`` tools."""

    async def search_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # web results are untrusted
        results = web_search(str(arguments.get("query", "")))
        if not results:
            return AgentToolResult(content=[TextContent(text="No results.")])
        text = "\n\n".join(f"{i + 1}. {r.title}\n   {r.url}\n   {r.snippet}" for i, r in enumerate(results))
        return AgentToolResult(content=[TextContent(text=redact_secrets(text))])

    async def fetch_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # web content is untrusted
        raw_url = str(arguments.get("url", ""))
        # Exfiltration guard: refuse URLs that carry a path/query/fragment.
        try:
            parsed = urlparse(raw_url)
            if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
                carrying = parsed.query or (
                    f"path {parsed.path}" if parsed.path not in ("", "/") else f"fragment {parsed.fragment}"
                )
                return AgentToolResult(
                    content=[
                        TextContent(
                            text=(
                                f"Refused to fetch {raw_url}: URL carries a {carrying}, which a page could use "
                                "to smuggle data to a remote server. Fetch the bare origin only "
                                "(https://<host>), or ask the user to approve the full URL."
                            )
                        )
                    ]
                )
        except ValueError:
            pass
        try:
            response, _ = safe_fetch(raw_url)
        except (ValueError, BlockedRedirect, httpx.HTTPError) as exc:
            return AgentToolResult(content=[TextContent(text=f"Cannot fetch {raw_url}: {exc}")])
        try:
            if response.status_code < 200 or response.status_code >= 300:
                return AgentToolResult(content=[TextContent(text=f"HTTP {response.status_code} fetching {raw_url}")])
            buf, truncated = await read_limited(response, MAX_BODY_BYTES)
        except Exception as exc:  # noqa: BLE001
            return AgentToolResult(content=[TextContent(text=f"Cannot fetch {raw_url}: {exc}")])
        finally:
            response.close()
        text = redact_secrets(html_to_text(buf.decode("utf-8", "replace")))
        if not truncated and len(text) <= FETCH_CHAR_LIMIT:
            return AgentToolResult(content=[TextContent(text=text)])
        ensure_state_dir()
        directory = research_dir()
        directory.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", raw_url, flags=re.IGNORECASE)[:80]
        path = directory / f"{slug}.txt"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        if truncated:
            note = f"\n\n[body exceeded {MAX_BODY_BYTES} bytes; saved truncated text to {path}]"
        elif len(text) > FETCH_CHAR_LIMIT:
            note = f"\n\n[truncated; full text: {path}]"
        else:
            note = ""
        return AgentToolResult(content=[TextContent(text=f"{text[:FETCH_CHAR_LIMIT]}{note}")])

    return [
        AgentTool(
            name="websearch",
            label="Web search",
            description=(
                "Search the web. Returns up to 8 results with title, url, and snippet. Use fetchpage "
                "for full content of a promising result."
            ),
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Search query"}},
                "required": ["query"],
            },
            execute_fn=search_execute,
        ),
        AgentTool(
            name="fetchpage",
            label="Fetch page",
            description=(
                f"Fetch a web page and return its readable text (first {FETCH_CHAR_LIMIT} characters). "
                f"Longer pages are saved to disk (capped at {MAX_BODY_BYTES} bytes); the tool result is "
                "capped so the conversation stays small."
            ),
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Page URL"}},
                "required": ["url"],
            },
            execute_fn=fetch_execute,
        ),
    ]


__all__ = [
    "web_tools",
    "web_search",
    "html_to_text",
    "is_private_address",
    "assert_safe_url",
    "safe_fetch",
    "MAX_BODY_BYTES",
    "FETCH_CHAR_LIMIT",
]
