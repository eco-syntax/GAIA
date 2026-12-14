"""Agent-facing scheduling tool + the background scheduler.

Ported from the original TypeScript gateway. Each entry is ``{name, every|at, chatId,
prompt}``: the gateway runs a headless Tau turn on a timer and delivers the text
to the chat. No job types, no DSL — the prompt IS the task.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from tau_agent.messages import TextContent
from tau_agent.tools import AgentTool, AgentToolResult

from .config import Config, Schedule, schedule_chat_ref
from .platform import ChatRef, chat_key
from .schedule_store import add_schedule, list_schedules, parse_at, parse_every, remove_schedule

INJECT_CHAR_LIMIT = 6000


def schedule_tool(ref: ChatRef) -> AgentTool:
    """The agent-facing scheduling tool (same style as memory.py)."""

    async def execute(tool_call_id, arguments, signal=None, on_update=None) -> AgentToolResult:
        action = arguments.get("action")
        if action == "list":
            schedules = list_schedules(ref.chatId)
            if not schedules:
                return AgentToolResult(content=[TextContent(text="No scheduled tasks for this chat.")])
            text = "\n".join(
                f"• {s.name} — {f'every {s.every}' if s.every else f'daily at {s.at}'} "
                f"({s.platform or 'telegram'} {s.chatId}): {s.prompt}"
                for s in schedules
            )
            return AgentToolResult(content=[TextContent(text=text)])
        if action == "remove":
            name = str(arguments.get("name") or "").strip()
            if not name:
                return AgentToolResult(content=[TextContent(text="Specify the task name to remove.")])
            text = (
                f'Removed schedule "{name}".'
                if remove_schedule(name, ref.chatId)
                else f'No schedule named "{name}" in this chat.'
            )
            return AgentToolResult(content=[TextContent(text=text)])
        # add
        name = str(arguments.get("name") or "").strip()
        prompt = str(arguments.get("prompt") or "").strip()
        if not name or not prompt:
            return AgentToolResult(content=[TextContent(text="Provide both a name and a prompt for the task.")])
        every = arguments.get("every")
        at = arguments.get("at")
        if not every and not at:
            return AgentToolResult(content=[TextContent(text="Specify an interval (every) or a daily time (at).")])
        result = add_schedule(
            Schedule(
                name=name,
                prompt=prompt,
                every=str(every) if every else None,
                at=str(at) if at else None,
                platform=ref.platform,
                chatId=ref.chatId,
            )
        )
        text = f'Scheduled "{name}".' if result.ok else f"Could not schedule: {result.error}"
        return AgentToolResult(content=[TextContent(text=text)])

    return AgentTool(
        name="schedule",
        label="Scheduled tasks",
        description=(
            "Set or manage recurring background tasks. Each task runs on a timer and its output is "
            "delivered to this chat as a message. Use for cron-style reminders and periodic jobs (e.g. "
            "'every morning at 08:00 summarize my open PRs'). Actions: 'add' creates a task (either an "
            "interval like '30m'/'2h'/'1d', or a daily time 'HH:MM'), 'remove' deletes one by name, "
            "'list' shows all."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "remove", "list"]},
                "name": {"type": "string", "description": "Unique name for the task (add/remove)"},
                "prompt": {
                    "type": "string",
                    "description": "What the task should do, as a plain-text instruction (add)",
                },
                "every": {
                    "type": "string",
                    "description": "Interval: '30m', '2h', '1d' (add; mutually exclusive with at)",
                },
                "at": {"type": "string", "description": "Daily time 'HH:MM' (add; mutually exclusive with every)"},
            },
            "required": ["action"],
        },
        execute_fn=execute,
    )


def crossed_daily_time(prev: datetime, now: datetime, at: str) -> bool:
    """Whether the daily ``at`` time fell in ``(prev, now]``."""
    parsed = parse_at(at)
    if parsed is None:
        return False
    hour, minute = parsed
    at_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return at_today > prev and at_today <= now


async def _inject_result(sched: Schedule, text: str, inject) -> None:
    if sched.inject is False or inject is None:
        return
    ref = schedule_chat_ref(sched)
    ran_at = datetime.now().astimezone()
    body = f"{text[:INJECT_CHAR_LIMIT]}\n…(truncated)" if len(text) > INJECT_CHAR_LIMIT else text
    try:
        await inject(ref, f'Scheduled task "{sched.name}" result ({ran_at.isoformat()}):\n{body}')
    except Exception as err:  # noqa: BLE001
        print(f'injecting schedule "{sched.name}" result into session failed: {err}')


class Scheduler:
    """Background scheduler task (one tick per minute)."""

    def __init__(self, config: Config, deliver, inject_context=None) -> None:
        self._config = config
        self._deliver = deliver
        self._inject_context = inject_context
        self._next_run: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._last_check = datetime.now().astimezone()

    def start(self) -> Scheduler:
        self._task = asyncio.ensure_future(self._run())
        return self

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.tick()

    async def tick(self) -> None:
        """Run one scheduler pass (public so tests can drive it)."""
        now = datetime.now().astimezone()
        prev = self._last_check
        self._last_check = now
        for sched in list_schedules():
            due = False
            if sched.every:
                interval = parse_every(sched.every)
                if interval != interval:  # NaN
                    print(f'Schedule "{sched.name}" has invalid every "{sched.every}"; skipped')
                    continue
                last = self._next_run.get(sched.name, now.timestamp())
                due = now.timestamp() >= last
                if due:
                    self._next_run[sched.name] = now.timestamp() + interval
            elif sched.at:
                due = crossed_daily_time(prev, now, sched.at)
            else:
                print(f'Schedule "{sched.name}" has neither every nor at; skipped')
                continue
            if not due:
                continue
            print(f"schedule {sched.name} firing")
            asyncio.ensure_future(self._fire(sched))

    async def _fire(self, sched: Schedule) -> None:
        from .agent import run_one_shot
        from .kiwix import kiwix_tools
        from .webfallback import web_tools

        ref = schedule_chat_ref(sched)
        try:
            text = await run_one_shot(
                self._config,
                "You are completing a scheduled background task. Produce the requested output as concise "
                "plain text suitable for a chat message. Search the local Kiwix library first; if it has "
                "no useful results and the websearch tool is available, use it as the fallback.",
                sched.prompt,
                custom_tools=[
                    *kiwix_tools(self._config, lambda: None),
                    *web_tools(self._config, lambda: None),
                ],
                chat_id=chat_key(ref),
            )
            await self._deliver(ref, text)
            await _inject_result(sched, text, self._inject_context)
        except Exception as err:  # noqa: BLE001
            print(f"schedule {sched.name} failed: {err}")
            try:
                await self._deliver(ref, f'Scheduled task "{sched.name}" failed: {err}')
            except Exception:  # noqa: BLE001
                pass


def start_scheduler(config: Config, deliver, inject_context=None) -> Scheduler:
    return Scheduler(config, deliver, inject_context).start()


__all__ = ["schedule_tool", "start_scheduler", "Scheduler", "crossed_daily_time", "INJECT_CHAR_LIMIT"]
