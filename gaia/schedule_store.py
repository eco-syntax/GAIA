"""Live schedule registry.

Ported from the original TypeScript gateway. Schedules live in
``~/.gaia/schedules.json`` and are loaded into memory ONCE at boot. The
scheduler re-consults that in-memory list every tick, so add/remove via the
schedule tool take effect without a restart.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import config
from .config import Schedule

_every_re = re.compile(r"^(\d+)([mhd])$")
_at_re = re.compile(r"^(\d{1,2}):(\d{2})$")

_schedules: list[Schedule] = []


def _file() -> Path:
    return Path(config.state_dir) / "schedules.json"


def load_schedules() -> None:
    """Load the persisted registry into memory at boot."""
    global _schedules
    try:
        raw = json.loads(_file().read_text("utf-8"))
        _schedules = [_schedule_from_dict(item) for item in raw] if isinstance(raw, list) else []
    except (FileNotFoundError, json.JSONDecodeError, OSError, TypeError):
        _schedules = []


def _schedule_from_dict(item: dict) -> Schedule:
    return Schedule(
        name=item.get("name", ""),
        chatId=item.get("chatId", ""),
        prompt=item.get("prompt", ""),
        every=item.get("every"),
        at=item.get("at"),
        platform=item.get("platform"),
        inject=item.get("inject"),
    )


def _schedule_to_dict(schedule: Schedule) -> dict:
    out: dict = {"name": schedule.name}
    if schedule.every is not None:
        out["every"] = schedule.every
    if schedule.at is not None:
        out["at"] = schedule.at
    if schedule.platform is not None:
        out["platform"] = schedule.platform
    out["chatId"] = schedule.chatId
    out["prompt"] = schedule.prompt
    if schedule.inject is not None:
        out["inject"] = schedule.inject
    return out


def parse_every(every: str) -> float:
    """Parse an interval like ``"30m"``, ``"2h"``, ``"1d"`` into seconds. NaN if invalid."""
    match = _every_re.match(every)
    if not match:
        return float("nan")
    n = int(match.group(1))
    return n * {"m": 60, "h": 3600, "d": 86400}[match.group(2)]


def parse_at(at: str) -> tuple[int, int] | None:
    """Parse a daily ``"HH:MM"`` time (24h). Returns ``(h, min)`` or None."""
    match = _at_re.match(at)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _persist() -> None:
    config.ensure_state_dir()
    _file().write_text(json.dumps([_schedule_to_dict(s) for s in _schedules], indent=2) + "\n", encoding="utf-8")
    _file().chmod(0o600)


def list_schedules(chat_id: int | str | None = None) -> list[Schedule]:
    """Snapshot of the live registry, optionally scoped to one chat."""
    if chat_id is None:
        return list(_schedules)
    return [s for s in _schedules if str(s.chatId) == str(chat_id)]


class AddResult:
    def __init__(self, ok: bool, error: str | None = None) -> None:
        self.ok = ok
        self.error = error


def add_schedule(schedule: Schedule) -> AddResult:
    name = (schedule.name or "").strip()
    prompt = (schedule.prompt or "").strip()
    if not name:
        return AddResult(False, "a name is required")
    if not prompt:
        return AddResult(False, "a prompt is required")
    if schedule.every and schedule.at:
        return AddResult(False, "use either every or at, not both")
    if schedule.every:
        if parse_every(schedule.every) != parse_every(schedule.every):  # NaN check
            return AddResult(False, f'invalid interval "{schedule.every}" — use e.g. "30m", "2h", "1d"')
    elif schedule.at:
        if parse_at(schedule.at) is None:
            return AddResult(False, f'invalid time "{schedule.at}" — use "HH:MM" (24h)')
    else:
        return AddResult(False, "specify an interval (every) or a daily time (at)")
    if any(existing.name == name for existing in _schedules):
        return AddResult(False, f'a schedule named "{name}" already exists')
    schedule.name = name
    schedule.prompt = prompt
    _schedules.append(schedule)
    _persist()
    return AddResult(True)


def remove_schedule(name: str, chat_id: int | str) -> bool:
    """Remove by exact name, scoped to a chat."""
    global _schedules
    before = len(_schedules)
    _schedules = [s for s in _schedules if s.name != name or str(s.chatId) != str(chat_id)]
    if len(_schedules) != before:
        _persist()
        return True
    return False


def reset() -> None:
    _schedules.clear()


__all__ = ["load_schedules", "parse_every", "parse_at", "list_schedules", "add_schedule", "remove_schedule", "reset"]
