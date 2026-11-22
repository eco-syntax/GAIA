"""Markdown → chat-format converters.

Ported from the original TypeScript gateway. Order matters: code blocks are pulled out first,
the rest is HTML-escaped before inline transforms.
"""

from __future__ import annotations

import html
import re

_CODE_BLOCK_RE = re.compile(r"```[a-z]*\n?([\s\S]*?)```")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC_STAR_RE = re.compile(r"(^|\s)\*([^*\n]+)\*")
_ITALIC_UNDERSCORE_RE = re.compile(r"(^|\s)_([^_\n]+)_")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*]\s+", re.MULTILINE)
_QUOTE_RE = re.compile(r"^\s*&gt;\s+", re.MULTILINE)
_ORDERED_RE = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
_RULE_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$", re.MULTILINE)
_THINKING_RE = re.compile(r"<thinking>[\s\S]*?</thinking>", re.IGNORECASE)


def _escape_html(text: str) -> str:
    return html.escape(text, quote=True).replace("&#x27;", "&#39;")


def to_telegram_html(markdown: str) -> str:
    """Convert model markdown to Telegram HTML so formatting renders."""
    blocks: list[str] = []

    def _pull(match: re.Match[str]) -> str:
        blocks.append(f"<pre>{_escape_html(match.group(1).rstrip())}</pre>")
        return f"\x00BLOCK{len(blocks) - 1}\x00"

    text = _CODE_BLOCK_RE.sub(_pull, markdown)
    text = _escape_html(text)
    text = _INLINE_CODE_RE.sub(r"<code>\1</code>", text)
    text = _BOLD_RE.sub(r"<b>\1</b>", text)
    text = _ITALIC_STAR_RE.sub(r"\1<i>\2</i>", text)
    text = _ITALIC_UNDERSCORE_RE.sub(r"\1<i>\2</i>", text)
    text = _LINK_RE.sub(r'<a href="\2">\1</a>', text)
    text = _HEADING_RE.sub(r"<b>\1</b>", text)
    text = _BULLET_RE.sub("• ", text)
    text = _QUOTE_RE.sub("❝ ", text)
    text = re.sub(
        r"\x00BLOCK(\d+)\x00", lambda m: blocks[int(m.group(1))] if int(m.group(1)) < len(blocks) else "", text
    )
    return text.strip()


def strip_reasoning(text: str) -> str:
    """Drop reasoning sections that leak into text blocks as ``<thinking>`` tags."""
    return _THINKING_RE.sub(" ", text)


def to_spoken_text(markdown: str) -> str:
    """Convert model markdown to plain prose for TTS."""
    text = strip_reasoning(markdown)
    text = _CODE_BLOCK_RE.sub(lambda m: m.group(1).strip(), text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _BOLD_RE.sub(r"\1", text)
    text = _ITALIC_STAR_RE.sub(r"\1\2", text)
    text = _ITALIC_UNDERSCORE_RE.sub(r"\1\2", text)
    text = _LINK_RE.sub(r"\1", text)
    text = _HEADING_RE.sub(r"\1", text)
    text = _BULLET_RE.sub("", text)
    text = _ORDERED_RE.sub("", text)
    text = re.sub(r"^\s*(?:&gt;|>)\s+", "", text, flags=re.MULTILINE)
    text = _RULE_RE.sub("", text)
    lines = [line.strip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


__all__ = ["to_telegram_html", "strip_reasoning", "to_spoken_text"]
