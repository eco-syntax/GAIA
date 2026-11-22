"""Plan mode: steering prompts and the scoped ``write_plan`` tool.

Ported from the original TypeScript gateway.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from .config import STATE_DIR

PLANS_DIR = STATE_DIR / "plans"

PLAN_PROMPT = """[PLAN MODE]
You are in plan mode — a read-only exploration and planning mode. Explore the
codebase (read files, search, run read-only bash), discuss the approach, and
refine the plan through conversation. Do NOT implement anything yet.

The goal is to produce a concise, decision-complete plan and persist it as a
markdown file with the write_plan tool. The plan will be implemented either
in-session (/act) or by a fresh delegated session (/delegate <file>), so it
must stand alone — no decisions left to the implementer.

Iterate with the user until the plan is agreed, then write it to disk with
write_plan. You can revise it (re-run write_plan with the same filename)."""

ACT_PROMPT = """[ACT MODE]
You are in act mode — implement the agreed plan. Bash is approved and file
writes are enabled. Make the changes, run tests or builds if available, and
report what you did. The plan was discussed and agreed in the conversation
above; refer back to it if you need to recall a decision."""

MODE_ENDED = """[MODE ENDED]
You are back in normal mode. The plan/act steering no longer applies — respond
to the user's current request normally."""


def plans_dir() -> Path:
    """Where plan-mode sessions persist plans for /delegate to pick up."""
    return Path(os.environ.get("GAIA_STATE") or STATE_DIR) / "plans"


def write_plan_tool() -> AgentTool:
    """A write tool scoped to the plans directory, so a plan-mode session can
    persist its plan without gaining arbitrary file-write access."""

    async def execute(
        tool_call_id: str,
        arguments: dict[str, Any],
        signal=None,
        on_update=None,
    ) -> AgentToolResult:
        directory = plans_dir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        filename = str(arguments.get("filename", ""))
        safe = Path(filename).name
        if safe.lower().endswith(".md"):
            safe = safe[:-3]
        safe = safe + ".md"
        (directory / safe).write_text(str(arguments.get("content", "")), encoding="utf-8")
        (directory / safe).chmod(0o600)
        return AgentToolResult(
            content=[
                TextContent(
                    text=(
                        f"Plan written to {safe}.\n\nImplement it with /act (same session) or "
                        f"/delegate {safe} (fresh session)."
                    )
                )
            ]
        )

    return AgentTool(
        name="write_plan",
        label="write_plan",
        description=(
            "Write a plan markdown file to the plans directory. Use in plan mode to persist the "
            "agreed plan so it can be implemented later (/act in-session, or /delegate <file> in a "
            "fresh session). Pass the full plan content in markdown."
        ),
        parameters={
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Plan filename, e.g. 'add-login.md' (the .md extension is added if missing; path components are stripped).",
                },
                "content": {"type": "string", "description": "Full plan content in markdown."},
            },
            "required": ["filename", "content"],
        },
        execute_fn=execute,
    )


__all__ = ["PLAN_PROMPT", "ACT_PROMPT", "MODE_ENDED", "plans_dir", "write_plan_tool", "PLANS_DIR"]
