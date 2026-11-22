"""Ported from the original TypeScript self-check: reply-URL verification."""

from __future__ import annotations

from types import SimpleNamespace

from gaia.agent import verify_reply_urls


def test_verify_reply_urls() -> None:
    session = SimpleNamespace(
        messages=[
            SimpleNamespace(role="user", content="Check https://example.com/start please"),
            SimpleNamespace(
                role="assistant",
                content=[SimpleNamespace(type="toolCall", arguments={"url": "https://example.com"})],
            ),
            SimpleNamespace(role="toolResult", content=[SimpleNamespace(text="Example Domain")]),
        ]
    )
    reply = (
        "Population is 8.4M.\n"
        "https://example.com\n"
        "https://example.com/start\n"
        "https://en.wikipedia.org/wiki/New_York_City\n"
        "https://invented.example/fake"
    )
    out = verify_reply_urls(session, reply)
    assert "https://example.com\n" in out
    assert "https://example.com/start" in out
    assert "en.wikipedia.org" not in out
    assert "invented.example" not in out
    assert out.count("[unverified link removed]") == 2
