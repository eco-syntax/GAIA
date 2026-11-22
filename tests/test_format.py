"""Ported from the original TypeScript self-check."""

from __future__ import annotations

from gaia.format import strip_reasoning, to_spoken_text, to_telegram_html


def test_markdown_syntax_not_spoken() -> None:
    assert to_spoken_text("**bold** text") == "bold text"
    assert to_spoken_text("_italic_ and *italic*") == "italic and italic"
    assert to_spoken_text("use `git status`") == "use git status"
    assert to_spoken_text("# Heading") == "Heading"
    assert to_spoken_text("- one\n- two") == "one\ntwo"
    assert to_spoken_text("1. first\n2. second") == "first\nsecond"
    assert to_spoken_text("> quoted") == "quoted"
    assert to_spoken_text("[see docs](https://example.com)") == "see docs"
    assert to_spoken_text("plain prose") == "plain prose"


def test_fenced_code_keeps_content_drops_fences() -> None:
    assert to_spoken_text("Run:\n```bash\ngit status\n```") == "Run:\ngit status"


def test_reasoning_not_spoken() -> None:
    assert to_spoken_text("<thinking>The user wants git help.</thinking>Run git status.") == "Run git status."
    assert to_spoken_text("<thinking>step one</thinking>answer<thinking>step two</thinking>") == "answer"


def test_strip_reasoning() -> None:
    assert strip_reasoning("<thinking>hidden</thinking>shown") == " shown"
    assert strip_reasoning("<THINKING>hidden</THINKING>shown") == " shown"
    assert strip_reasoning("no tags here") == "no tags here"


def test_telegram_html() -> None:
    assert to_telegram_html("**bold**") == "<b>bold</b>"
    assert to_telegram_html("use `git status`") == "use <code>git status</code>"
