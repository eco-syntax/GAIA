"""Message-attachment support.

Ported from the original TypeScript gateway: download attached files from any platform
into a per-chat inbox and expose an ``open_attachment`` tool so the agent can
read their text content without ungated file tools. The tool only ever reads
files under its own inbox directory, so it does not reopen the read/file-access
hole the chat sessions deliberately close.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from .config import state_dir
from .platform import ChatAttachment, ChatRef
from .web import MAX_BODY_BYTES

TEXT_LIMIT = 20_000
_TEXT_MIME_RE = re.compile(
    r"^(text/|application/(json|xml|yaml|javascript|x-javascript|csv|sql|svg|rtf|ld\+json)|image/svg\+xml)",
    re.IGNORECASE,
)
_TEXT_EXT = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".xml",
    ".yml",
    ".yaml",
    ".csv",
    ".tsv",
    ".log",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".sh",
    ".bash",
    ".js",
    ".ts",
    ".py",
    ".rb",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".h",
    ".cpp",
    ".sql",
    ".svg",
    ".html",
    ".htm",
    ".css",
    ".diff",
    ".patch",
}


def is_text_mime(att: ChatAttachment) -> bool:
    if att.mime and _TEXT_MIME_RE.match(att.mime):
        return True
    if att.name:
        return Path(att.name).suffix.lower() in _TEXT_EXT
    return False


def inbox_dir(ref: ChatRef) -> Path:
    """Directory holding this chat's downloaded attachments."""
    return Path(state_dir) / "attachments" / f"{ref.platform}:{ref.chatId}"


def _safe_name(name: str) -> str:
    base = Path(name).name
    base = re.sub(r"\s+", "_", base)
    base = re.sub(r"[^a-zA-Z0-9._-]", "_", base)
    return base or "attachment"


async def save_attachment(ref: ChatRef, att: ChatAttachment, platform) -> tuple[Path, bytes, bool]:
    """Download an attachment's bytes into the chat's inbox and return the path."""
    if not platform.supports_attachments:
        raise RuntimeError("platform cannot fetch attachments")
    data = await platform.get_attachment(att)
    truncated = len(data) > MAX_BODY_BYTES
    buf = data[:MAX_BODY_BYTES] if truncated else data
    directory = inbox_dir(ref)
    directory.mkdir(parents=True, exist_ok=True)
    stem = _safe_name(att.name or "attachment")
    dot = stem.rfind(".")
    base = stem[:dot] if dot > 0 else stem
    ext = stem[dot:] if dot > 0 else ""
    name = f"{base}{ext}"
    n = 1
    while (directory / name).exists():
        name = f"{base}-{n}{ext}"
        n += 1
    path = directory / name
    # Never overwrite an existing file.
    with open(path, "xb") as handle:
        handle.write(buf)
    path.chmod(0o600)
    return path, buf, truncated


def _extract_text(att: ChatAttachment, data: bytes) -> str:
    if not is_text_mime(att):
        kb = round(len(data) / 1024)
        mime = f" ({att.mime})" if att.mime else ""
        return (
            f"[binary attachment {att.name or 'file'}{mime}: {kb} KB of non-text bytes, not shown inline. "
            "Read it on disk or process it with a tool.]"
        )
    text = data.decode("utf-8", "replace").replace("\x00", "").strip()
    if not text:
        return "(empty file)"
    if len(text) > TEXT_LIMIT:
        return f"{text[:TEXT_LIMIT]}\n\n[truncated: file is {len(text)} chars]"
    return text


def _guess_mime(name: str) -> str | None:
    return {
        ".txt": "text/plain",
        ".md": "text/markdown",
        ".json": "application/json",
        ".xml": "application/xml",
        ".csv": "text/csv",
        ".yml": "text/yaml",
        ".yaml": "text/yaml",
        ".log": "text/plain",
        ".sh": "text/x-shellscript",
        ".py": "text/x-python",
        ".js": "text/javascript",
        ".ts": "text/x-typescript",
        ".html": "text/html",
        ".htm": "text/html",
        ".css": "text/css",
        ".svg": "image/svg+xml",
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }.get(Path(name).suffix.lower())


def attachment_tool(ref: ChatRef, taint) -> AgentTool:
    """The ``open_attachment`` tool for chat sessions."""
    directory = inbox_dir(ref)

    def describe() -> str:
        if not directory.exists():
            return "(none)"
        entries = []
        for name in sorted(p.name for p in directory.iterdir()):
            try:
                entries.append(f"- {name} ({os.stat(directory / name).st_size} bytes)")
            except OSError:
                entries.append(f"- {name}")
        return "\n".join(entries)

    async def execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        taint()
        name = str(arguments.get("name", ""))
        if name.strip().lower() == "list":
            return AgentToolResult(content=[TextContent(text=f"Attachments on disk:\n{describe() or '(none yet)'}")])
        # Resolve strictly inside the inbox: never follow ../ out of it.
        target = (directory / name).resolve()
        base = directory.resolve()
        if target != base and base not in target.parents:
            return AgentToolResult(
                content=[TextContent(text=f"Refusing to open {name}: outside the attachment inbox.")]
            )
        if not target.exists() or not target.is_file():
            return AgentToolResult(
                content=[TextContent(text=f'No such attachment "{name}". List them with open_attachment list.')]
            )
        data = target.read_bytes()
        att = ChatAttachment(id="", name=target.name, mime=_guess_mime(target.name))
        return AgentToolResult(content=[TextContent(text=_extract_text(att, data))])

    return AgentTool(
        name="open_attachment",
        label="Open attachment",
        description=(
            "Read the text content of a file the user attached to this chat (documents, configs, logs, "
            "code). Attachment files live in this chat's attachment inbox. List available attachments by "
            "passing 'list'. Returns the file's text (capped); binary files (PDFs, images) report their "
            "mime/size instead since their bytes aren't readable as text here."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": 'Inbox filename to open, or "list" for the available attachments.',
                }
            },
            "required": ["name"],
        },
        execute_fn=execute,
    )


__all__ = ["save_attachment", "attachment_tool", "inbox_dir", "is_text_mime", "MAX_BODY_BYTES"]
