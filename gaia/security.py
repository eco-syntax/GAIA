"""Deny-by-default bash gate.

Ported from the original TypeScript gateway. Registers a custom tool named ``bash`` so every
command from any chat or schedule flows through one gate we own.

There is NO command allowlist: any allowlisted binary that can spawn a
subprocess grants arbitrary command execution, so this gate is friction, not
containment — a determined model defeats it. Real isolation is the operator's
job: run the whole process in a container, VM, or dedicated user account (see
docs/security.md). What the gate buys is a human in the loop and friction at
the obvious footguns:

* the gate is CLOSED by default — the tool refuses every command;
* ``/bash`` approves non-destructive commands for a chat;
* destructive commands need a one-shot ``/bash force``;
* ``/act`` and ``/delegate`` mark the chat ``trusted`` and skip the friction tier.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult, ToolCancellationToken

OUTPUT_CHAR_LIMIT = 20_000
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600

# Secret redaction: any environment value whose name looks like a credential is
# replaced wherever it appears in tool output. Best-effort only — an obfuscated
# exfil defeats it, so treat it as noise reduction, not a control.
_SECRET_VALUES = [
    value
    for name, value in os.environ.items()
    if re.search(r"TOKEN|KEY|SECRET|PASSWORD|PAT\b", name, re.IGNORECASE) and value and len(value) >= 12
]


def redact_secrets(text: str) -> str:
    """Replace known secret values in tool output."""
    out = text
    for secret in _SECRET_VALUES:
        while secret in out:
            out = out.replace(secret, "[redacted]")
    return out


# Headless one-shot sessions (scheduled tasks) have no user present to approve a
# command, so their bash tool always stays closed.
NO_CHAT = "__no_chat__"

# Destructive-command patterns for the friction tier. This is NOT a denylist: a
# flagged command still runs after /bash force, so the property is "second
# approval for footguns", not "blocked forever".
_DESTRUCTIVE_PATTERNS = [
    re.compile(r"(?<!git )\brm\b[^|;&<>()]*(-\w*[rR]|--recursive)"),
    re.compile(r"\bdd\b[^|;&<>()]*of=/dev/"),
    re.compile(r"\b(mkfs\w*|shred)\b"),
    re.compile(r"\bgit\s+push\b[^|;&]*(--force(?![\w-])|\s-f(?![\w-]))"),
    re.compile(r">\s*/dev/(sd|nvme|disk|mmcblk)"),
    re.compile(r"\bsudo\b"),
    re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"),
    re.compile(r"\bchmod\b[^|;&]*\b777\b"),
    re.compile(r"\bchown\b[^|;&]*\s-R\b"),
    re.compile(r"\b(curl|wget)\b[^|;]*\|\s*(sh|bash)\b"),
]


def is_destructive(command: str) -> bool:
    """Whether a command warrants a second confirmation after /bash opened the gate."""
    return any(pattern.search(command) for pattern in _DESTRUCTIVE_PATTERNS)


class BashGate:
    """Per-chat bash gate with two approval levels plus a one-shot bypass."""

    def __init__(self) -> None:
        self._approved: dict[str, str] = {}
        self._force: set[str] = set()

    def blocked(self, chat_id: str) -> bool:
        return chat_id == NO_CHAT or chat_id not in self._approved

    def trusted(self, chat_id: str) -> bool:
        return self._approved.get(chat_id) == "trusted"

    def allow(self, chat_id: str) -> None:
        if chat_id == NO_CHAT:
            return
        self._approved[chat_id] = "open"
        self._force.discard(chat_id)

    def trust(self, chat_id: str) -> None:
        if chat_id == NO_CHAT:
            return
        self._approved[chat_id] = "trusted"
        self._force.discard(chat_id)

    def force_next(self, chat_id: str) -> None:
        if chat_id == NO_CHAT:
            return
        self._force.add(chat_id)

    def consume_force(self, chat_id: str) -> bool:
        has = chat_id in self._force
        self._force.discard(chat_id)
        return has

    def block(self, chat_id: str) -> None:
        self._approved.pop(chat_id, None)
        self._force.discard(chat_id)

    def reset(self, chat_id: str) -> None:
        self._approved.pop(chat_id, None)
        self._force.discard(chat_id)


bash_gate = BashGate()


async def _run_bash(command: str, timeout_s: int, signal: ToolCancellationToken | None) -> tuple[int, str]:
    cwd = os.environ.get("GAIA_WORKSPACE") or os.getcwd()
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )

    async def _communicate() -> tuple[int, str]:
        stdout, stderr = await proc.communicate()
        combined = (stdout + stderr).decode("utf-8", "replace").strip()
        return proc.returncode if proc.returncode is not None else -1, combined

    communicate_task = asyncio.ensure_future(_communicate())
    try:
        if signal is None:
            return await asyncio.wait_for(communicate_task, timeout=timeout_s)
        while True:
            done, _ = await asyncio.wait({communicate_task}, timeout=0.25)
            if communicate_task in done:
                return communicate_task.result()
            if signal.is_cancelled():
                proc.kill()
                raise asyncio.CancelledError
    except TimeoutError:
        proc.kill()
        try:
            code, output = await communicate_task
        except Exception:  # noqa: BLE001
            _code, output = -1, ""
        raise _BashTimeout(timeout_s, output) from None


class _BashTimeout(Exception):
    def __init__(self, timeout_s: int, output: str) -> None:
        super().__init__(f"Command timed out after {timeout_s} seconds")
        self.output = output


def _truncate(text: str) -> str:
    if len(text) > OUTPUT_CHAR_LIMIT:
        return f"{text[:OUTPUT_CHAR_LIMIT]}\n\n[truncated]"
    return text


def bash_gate_tool(chat_id: str, on_access=None) -> AgentTool:
    """Build the gated ``bash`` tool for a chat."""

    async def execute(
        tool_call_id: str,
        arguments: dict[str, Any],
        signal: ToolCancellationToken | None = None,
        on_update=None,
    ) -> AgentToolResult:
        command = str(arguments.get("command", ""))
        if bash_gate.blocked(chat_id):
            return AgentToolResult(
                content=[
                    TextContent(
                        text=(
                            f"Refused: bash is locked in this session, so `{command}` was not run. "
                            "Every bash command needs user approval here. Ask the user to run /bash to "
                            "approve bash for this session (it shows a security warning first)."
                        )
                    )
                ]
            )
        if not bash_gate.trusted(chat_id) and is_destructive(command) and not bash_gate.consume_force(chat_id):
            return AgentToolResult(
                content=[
                    TextContent(
                        text=(
                            f"Refused (destructive): `{command}` looks high-blast-radius (rm -r, sudo, mkfs, "
                            "git push --force, curl|sh, …) and was not run even though bash is approved. "
                            "Tell the user exactly what you wanted to run and why; they can approve this one "
                            "command with /bash force, or run it themselves."
                        )
                    )
                ]
            )
        if on_access is not None:
            on_access()  # command output (gh, git, ...) is untrusted — taint the session
        raw_timeout = arguments.get("timeout")
        try:
            timeout_s = int(raw_timeout) if raw_timeout is not None else DEFAULT_TIMEOUT_S
        except (TypeError, ValueError):
            timeout_s = DEFAULT_TIMEOUT_S
        timeout_s = min(max(timeout_s, 1), MAX_TIMEOUT_S)
        try:
            code, output = await _run_bash(command, timeout_s, signal)
        except _BashTimeout as exc:
            text = _truncate(redact_secrets(exc.output))
            raise RuntimeError(
                f"{text + chr(10) + chr(10) if text else ''}Command timed out after {timeout_s} seconds"
            ) from None
        except asyncio.CancelledError:
            raise
        text = _truncate(redact_secrets(output)) or "(no output)"
        if code != 0:
            raise RuntimeError(f"{text + chr(10) + chr(10) if text else ''}Command exited with code {code}")
        return AgentToolResult(content=[TextContent(text=text)])

    return AgentTool(
        name="bash",
        label="bash",
        description=(
            "Execute a bash command in the current working directory. Returns stdout and stderr, capped. "
            "Bash is gated: by default every command is refused and you must ask the user to approve "
            "bash for this session with /bash. If a command is refused, tell the user exactly what "
            "you wanted to run and ask them to run /bash. Even after bash is approved, high-blast-radius "
            "commands (rm -r, sudo, mkfs, git push --force, curl|sh, etc.) are refused once more; tell "
            "the user what you want to run and they can approve that one command with /bash force."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Bash command to execute"},
                "timeout": {
                    "type": "number",
                    "description": f"Timeout in seconds (default {DEFAULT_TIMEOUT_S}, max {MAX_TIMEOUT_S})",
                },
            },
            "required": ["command"],
        },
        execute_fn=execute,
    )


__all__ = [
    "BashGate",
    "bash_gate",
    "bash_gate_tool",
    "is_destructive",
    "redact_secrets",
    "NO_CHAT",
    "OUTPUT_CHAR_LIMIT",
]
