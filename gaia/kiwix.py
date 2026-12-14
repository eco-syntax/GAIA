"""Local-first Kiwix search and reading tools.

GAIA talks only to a configured ``kiwix-serve`` instance (normally on loopback)
and never to the public web. Kiwix's public ``/search`` endpoint returns RSS when
``format=xml`` is requested; article links point back into the same server's
``/content/`` tree. Both the search query and the article URL are bounded to
that configured origin, so a model cannot turn these tools into a general
network fetch primitive.
"""

from __future__ import annotations

import html as html_lib
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import ParseResult, unquote, urljoin, urlparse

import httpx
from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from .config import Config, ensure_state_dir, state_dir
from .net import MAX_BODY_BYTES, HttpError, read_limited
from .security import redact_secrets

DEFAULT_KIWIX_URL = "http://127.0.0.1:8090"
KIWIX_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
KIWIX_RESULT_LIMIT = 8
KIWIX_CHAR_LIMIT = 20_000
KIWIX_MAX_BODY_BYTES = MAX_BODY_BYTES


class KiwixError(Exception):
    """Kiwix is unavailable, misconfigured, or returned an unusable response."""


@dataclass(frozen=True)
class KiwixResult:
    title: str
    url: str
    snippet: str
    book: str = ""


def kiwix_url(config: Config | None = None) -> str:
    """Resolve the configured Kiwix base URL (``KIWIX_URL`` wins)."""
    configured = os.environ.get("KIWIX_URL") or (config.kiwixUrl if config is not None else None)
    return (configured or DEFAULT_KIWIX_URL).strip().rstrip("/")


def _base_url(raw: str) -> str:
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise KiwixError(f"invalid Kiwix URL: {raw}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise KiwixError(f"invalid Kiwix URL: {raw}")
    return raw.rstrip("/")


def _endpoint(base_url: str, name: str) -> str:
    return f"{base_url.rstrip('/')}/{name.lstrip('/')}"


def html_to_text(html: str) -> str:
    """Convert the small HTML fragments Kiwix returns into plain text."""
    text = re.sub(r"<script[\s\S]*?</script>", "", html, flags=re.IGNORECASE)
    text = re.sub(r"<style[\s\S]*?</style>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<nav[\s\S]*?</nav>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<footer[\s\S]*?</footer>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|li|h[1-6]|tr)>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    for needle, replacement in (
        ("&nbsp;", " "),
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", '"'),
        ("&#39;", "'"),
    ):
        text = text.replace(needle, replacement)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _child_text(element: ET.Element, path: str) -> str:
    child = element.find(path)
    return "".join(child.itertext()).strip() if child is not None else ""


def _result_link(base_url: str, raw: str) -> str:
    link = html_lib.unescape(raw.strip())
    if link.startswith("zim://"):
        link = "/content/" + link[len("zim://") :].lstrip("/")
    return urljoin(base_url.rstrip("/") + "/", link)


def parse_search_xml(body: bytes, base_url: str) -> list[KiwixResult]:
    """Parse Kiwix's RSS search response, including relative content links."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise KiwixError(f"Kiwix returned invalid search XML ({exc})") from exc
    results: list[KiwixResult] = []
    for item in root.findall(".//item"):
        title = html_to_text(_child_text(item, "title"))
        link = _child_text(item, "link")
        if not link:
            continue
        results.append(
            KiwixResult(
                title=title,
                url=_result_link(base_url, link),
                snippet=html_to_text(_child_text(item, "description")),
                book=html_to_text(_child_text(item, "book/title")),
            )
        )
    return results


def _search_params(
    query: str, books: tuple[str, ...], language: str | None, limit: int
) -> list[tuple[str, str | int | float | bool | None]]:
    params: list[tuple[str, str | int | float | bool | None]] = [
        ("pattern", query),
        ("format", "xml"),
        ("pageLength", str(max(1, min(limit, 140)))),
    ]
    if books:
        params.extend(("books.name", book) for book in books)
    elif language:
        params.append(("books.filter.lang", language))
    return params


def kiwix_search(
    query: str,
    *,
    base_url: str = DEFAULT_KIWIX_URL,
    books: tuple[str, ...] = (),
    language: str | None = None,
    limit: int = KIWIX_RESULT_LIMIT,
) -> list[KiwixResult]:
    """Search the local Kiwix library. Never contacts any other host."""
    query = query.strip()
    if not query:
        return []
    base = _base_url(base_url)
    try:
        response = httpx.get(
            _endpoint(base, "search"),
            params=_search_params(query, books, language, limit),
            headers={"accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"},
            timeout=KIWIX_TIMEOUT,
            follow_redirects=False,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise KiwixError(f"Kiwix is not reachable at {base}: {exc}") from exc
    if response.status_code != 200:
        detail = html_to_text(response.text[:4000])[:300]
        suffix = f": {detail}" if detail else ""
        raise KiwixError(f"Kiwix returned HTTP {response.status_code}{suffix}")
    return parse_search_xml(response.content, base)[:limit]


def _content_url(raw: str, base_url: str) -> str:
    """Allow only article URLs under this Kiwix server's ``/content/`` tree."""
    base = _base_url(base_url)
    parsed = urlparse(raw)
    if not parsed.hostname:
        raw = urljoin(base + "/", raw)
        parsed = urlparse(raw)
    if not parsed.hostname or parsed.scheme not in ("http", "https"):
        raise KiwixError("only Kiwix article URLs can be read")
    if parsed.username or parsed.password:
        raise KiwixError("refused Kiwix URL with embedded credentials")
    base_parsed = urlparse(base)

    def default_port(value: ParseResult) -> int:
        return value.port or (443 if value.scheme.lower() == "https" else 80)

    if (
        parsed.scheme.lower() != base_parsed.scheme.lower()
        or (parsed.hostname or "").lower() != (base_parsed.hostname or "").lower()
        or default_port(parsed) != default_port(base_parsed)
    ):
        raise KiwixError(f"refused non-Kiwix URL: {raw}")
    if parsed.query or parsed.fragment:
        raise KiwixError("refused Kiwix URL with a query or fragment")
    prefix = base_parsed.path.rstrip("/") + "/content/"
    if not parsed.path.startswith(prefix):
        raise KiwixError("refused URL outside the Kiwix content tree")
    decoded_parts = [unquote(part) for part in parsed.path.split("/")]
    if any(part in (".", "..") for part in decoded_parts) or "\\" in parsed.path:
        raise KiwixError("refused unsafe Kiwix content path")
    return raw


async def kiwix_read(url: str, *, base_url: str = DEFAULT_KIWIX_URL) -> tuple[str, bool]:
    """Fetch one local Kiwix article and return ``(text, truncated)``."""
    target = _content_url(url, base_url)
    try:
        async with (
            httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
            client.stream(
                "GET",
                target,
                headers={"user-agent": "GAIA local Kiwix reader"},
                timeout=KIWIX_TIMEOUT,
            ) as response,
        ):
            if response.status_code != 200:
                raise KiwixError(f"Kiwix returned HTTP {response.status_code} for {target}")
            try:
                body, truncated = await read_limited(response, KIWIX_MAX_BODY_BYTES)
            except HttpError as exc:
                raise KiwixError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise KiwixError(f"could not read Kiwix article: {exc}") from exc
    return html_to_text(body.decode("utf-8", "replace")), truncated


def _research_dir() -> Path:
    return Path(state_dir) / "research"


def kiwix_tools(config: Config, on_access=None) -> list[AgentTool]:
    """Build the local ``kiwixsearch`` and ``kiwixread`` tools."""

    async def search_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # local wiki content is still untrusted input
        query = str(arguments.get("query", ""))
        try:
            results = kiwix_search(
                query,
                base_url=kiwix_url(config),
                books=tuple(config.kiwixBooks),
                language=config.kiwixLanguage,
            )
        except KiwixError as exc:
            return AgentToolResult(content=[TextContent(text=f"Kiwix search failed: {exc}")])
        if not results:
            return AgentToolResult(
                content=[
                    TextContent(
                        text="No results in the local Kiwix library. If websearch is available, use it as the fallback."
                    )
                ]
            )
        text = "\n\n".join(
            f"{i + 1}. {r.title}\n   Book: {r.book or 'unknown'}\n   {r.url}\n   {r.snippet}"
            for i, r in enumerate(results)
        )
        return AgentToolResult(content=[TextContent(text=redact_secrets(text))])

    async def read_execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        if on_access is not None:
            on_access()  # Kiwix articles are untrusted input
        raw_url = str(arguments.get("url", ""))
        try:
            text, truncated = await kiwix_read(raw_url, base_url=kiwix_url(config))
        except (KiwixError, httpx.HTTPError) as exc:
            return AgentToolResult(content=[TextContent(text=f"Cannot read Kiwix article: {exc}")])
        text = redact_secrets(text)
        if not truncated and len(text) <= KIWIX_CHAR_LIMIT:
            return AgentToolResult(content=[TextContent(text=text)])
        ensure_state_dir()
        directory = _research_dir()
        directory.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", raw_url, flags=re.IGNORECASE)[:80]
        path = directory / f"kiwix-{slug}.txt"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        note = (
            f"\n\n[body exceeded {KIWIX_MAX_BODY_BYTES} bytes; saved truncated text to {path}]"
            if truncated
            else f"\n\n[truncated; full text: {path}]"
        )
        return AgentToolResult(content=[TextContent(text=f"{text[:KIWIX_CHAR_LIMIT]}{note}")])

    return [
        AgentTool(
            name="kiwixsearch",
            label="Kiwix search",
            description=(
                "Search the local Kiwix library (offline Wikipedia and other ZIM books). Returns up to "
                "8 results with title, book, URL, and snippet. Use kiwixread for an article's full text."
            ),
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Search query"}},
                "required": ["query"],
            },
            execute_fn=search_execute,
        ),
        AgentTool(
            name="kiwixread",
            label="Read Kiwix article",
            description=(
                f"Read an article from the local Kiwix library and return its text (first {KIWIX_CHAR_LIMIT} "
                f"characters). Longer articles are saved to disk (capped at {KIWIX_MAX_BODY_BYTES} bytes)."
            ),
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Article URL from kiwixsearch"}},
                "required": ["url"],
            },
            execute_fn=read_execute,
        ),
    ]


__all__ = [
    "DEFAULT_KIWIX_URL",
    "KIWIX_CHAR_LIMIT",
    "KIWIX_MAX_BODY_BYTES",
    "KiwixError",
    "KiwixResult",
    "html_to_text",
    "kiwix_read",
    "kiwix_search",
    "kiwix_tools",
    "kiwix_url",
    "parse_search_xml",
]
