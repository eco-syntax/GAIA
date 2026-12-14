"""Local-first Kiwix search and article-reading tests."""

from __future__ import annotations

import httpx
import pytest
from gaia.config import Config
from gaia.kiwix import (
    KiwixError,
    KiwixResult,
    kiwix_read,
    kiwix_search,
    kiwix_tools,
    parse_search_xml,
)

SEARCH_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <channel>
    <title>Search: ada</title>
    <opensearch:totalResults>2</opensearch:totalResults>
    <item>
      <title>Ada Lovelace</title>
      <link>/content/wikipedia_en_all_maxi/A/Ada_Lovelace</link>
      <description>Mathematician &amp; writer <b>Ada</b> Lovelace.</description>
      <book><title>Wikipedia</title></book>
      <wordCount>1,234</wordCount>
    </item>
    <item>
      <title>Analytical Engine</title>
      <link>http://127.0.0.1:8090/content/wikipedia_en_all_maxi/A/Analytical_Engine</link>
      <description>A mechanical general-purpose computer.</description>
      <book><title>Wikipedia</title></book>
    </item>
  </channel>
</rss>"""


def test_parse_search_xml_joins_links_and_strips_markup() -> None:
    results = parse_search_xml(SEARCH_XML, "http://127.0.0.1:8090")

    assert [r.title for r in results] == ["Ada Lovelace", "Analytical Engine"]
    assert [r.url for r in results] == [
        "http://127.0.0.1:8090/content/wikipedia_en_all_maxi/A/Ada_Lovelace",
        "http://127.0.0.1:8090/content/wikipedia_en_all_maxi/A/Analytical_Engine",
    ]
    assert results[0].snippet == "Mathematician & writer Ada Lovelace."
    assert results[0].book == "Wikipedia"


def test_kiwix_search_passes_book_and_language_filters(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_get(url: str, **kwargs):
        captured.update(url=url, **kwargs)
        return httpx.Response(200, content=SEARCH_XML, request=httpx.Request("GET", url))

    monkeypatch.setattr("gaia.kiwix.httpx.get", fake_get)

    results = kiwix_search(
        "ada",
        base_url="http://127.0.0.1:8090",
        books=("wikipedia_en_all_maxi",),
        language="eng",
        limit=3,
    )

    assert len(results) == 2
    assert captured["url"] == "http://127.0.0.1:8090/search"
    assert captured["params"] == [
        ("pattern", "ada"),
        ("format", "xml"),
        ("pageLength", "3"),
        ("books.name", "wikipedia_en_all_maxi"),
    ]
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False


def test_kiwix_search_uses_language_when_no_books(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_get(url: str, **kwargs):
        captured.update(params=kwargs["params"])
        return httpx.Response(200, content=SEARCH_XML, request=httpx.Request("GET", url))

    monkeypatch.setattr("gaia.kiwix.httpx.get", fake_get)

    kiwix_search("ada", base_url="http://127.0.0.1:8090", language="eng")
    assert ("books.filter.lang", "eng") in captured["params"]


def test_kiwix_search_reports_unreachable_server(monkeypatch) -> None:
    def fail(*_args, **_kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("gaia.kiwix.httpx.get", fail)

    with pytest.raises(KiwixError, match="not reachable"):
        kiwix_search("ada", base_url="http://127.0.0.1:8090")


def test_kiwix_search_surfaces_http_errors(monkeypatch) -> None:
    monkeypatch.setattr(
        "gaia.kiwix.httpx.get",
        lambda url, **_kwargs: httpx.Response(
            404, text="fulltext-search-unavailable", request=httpx.Request("GET", url)
        ),
    )

    with pytest.raises(KiwixError, match="HTTP 404"):
        kiwix_search("ada", base_url="http://127.0.0.1:8090")


async def test_kiwix_read_extracts_local_article(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"<html><body><h1>Ada</h1><p>Mathematician &amp; writer.</p></body></html>",
            request=request,
        )

    real_client = httpx.AsyncClient

    def make_client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("gaia.kiwix.httpx.AsyncClient", make_client)

    text, truncated = await kiwix_read(
        "http://127.0.0.1:8090/content/wikipedia_en_all_maxi/A/Ada_Lovelace",
        base_url="http://127.0.0.1:8090",
    )
    assert not truncated
    assert text == "Ada\nMathematician & writer."


async def test_kiwix_read_refuses_non_content_urls() -> None:
    for url in (
        "https://example.com/content/book/A/Page",
        "http://127.0.0.1:8090/search?pattern=secret",
        "http://127.0.0.1:8090/content/book/A/Page?q=secret",
        "http://127.0.0.1:8090/content/book/A/Page#fragment",
        "http://127.0.0.1:8090/content/../admin",
        "http://user:pass@127.0.0.1:8090/content/book/A/Page",
        "http://127.0.0.1:8091/content/book/A/Page",
    ):
        with pytest.raises(KiwixError):
            await kiwix_read(url, base_url="http://127.0.0.1:8090")


async def test_kiwix_tools_mark_results_untrusted_and_report_failures(monkeypatch) -> None:
    tainted = {"v": False}
    config = Config(kiwixUrl="http://127.0.0.1:8090", kiwixBooks=["wikipedia_en_all_maxi"])
    search, read = kiwix_tools(config, lambda: tainted.__setitem__("v", True))

    assert (search.name, read.name) == ("kiwixsearch", "kiwixread")

    monkeypatch.setattr(
        "gaia.kiwix.kiwix_search",
        lambda *_args, **_kwargs: [
            KiwixResult("Ada Lovelace", "http://127.0.0.1:8090/content/book/A/Ada", "Mathematician", "Wikipedia")
        ],
    )
    result = await search.execute_fn("call", {"query": "ada"})
    assert "Ada Lovelace" in result.content[0].text
    assert "Book: Wikipedia" in result.content[0].text
    assert tainted["v"]

    refused = await read.execute_fn("call", {"url": "https://example.com/secret"})
    assert "Cannot read Kiwix article" in refused.content[0].text
