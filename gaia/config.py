"""Gateway configuration: ``~/.gaia/config.toml`` loading and allow-list validation.

Ported from the original TypeScript gateway. ``GAIA_STATE`` points the registry
and state at a temp dir instead of the live ``~/.gaia`` (tests rely on this).
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .platform import ChatRef

STATE_DIR = Path(os.environ.get("GAIA_STATE") or (Path.home() / ".gaia"))
RESEARCH_DIR = STATE_DIR / "research"


def workspace_dir(config_workspace: str | None = None) -> Path:
    """The agent's working root — everything its file tools can reach.

    ``GAIA_WORKSPACE`` wins over the configured value, so a service manager or
    launcher can pin the path without editing ``config.toml``.
    """
    raw = config_workspace or os.environ.get("GAIA_WORKSPACE") or str(Path.home() / "gaia-workspace")
    return Path(raw).expanduser().resolve()


@dataclass
class Schedule:
    """One recurring background task."""

    name: str
    chatId: int | str
    prompt: str
    every: str | None = None
    at: str | None = None
    platform: str | None = None
    inject: bool | None = None


def schedule_chat_ref(schedule: Schedule) -> ChatRef:
    """Resolve a schedule's destination chat."""
    return ChatRef(platform=schedule.platform or "telegram", chatId=str(schedule.chatId))


@dataclass
class ModelSpec:
    """A ``provider/id`` model reference plus optional context overrides."""

    provider: str
    id: str
    contextWindow: int | None = None
    maxTokens: int | None = None


@dataclass
class Config:
    telegramBotToken: str | None = None
    allowedChatIds: list[str] = field(default_factory=list)
    allowedTelegramUserIds: list[str] = field(default_factory=list)
    slackBotToken: str | None = None
    slackAppToken: str | None = None
    allowedSlackChatIds: list[str] = field(default_factory=list)
    discordBotToken: str | None = None
    allowedDiscordChatIds: list[str] = field(default_factory=list)
    matrixHomeserver: str | None = None
    matrixUserId: str | None = None
    matrixAccessToken: str | None = None
    allowedMatrixRoomIds: list[str] = field(default_factory=list)
    model: ModelSpec | None = None
    planModel: ModelSpec | None = None
    actModel: ModelSpec | None = None
    piperVoice: str | None = None
    whisperModel: str | None = None
    allowedCommands: list[str] = field(default_factory=list)
    workspace: str | None = None
    kiwixUrl: str | None = None
    kiwixBooks: list[str] = field(default_factory=list)
    kiwixLanguage: str | None = None


def _raw_from_file() -> dict:
    path = STATE_DIR / "config.toml"
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Could not parse {path}: {exc}") from exc


def _toml_scalar(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_toml_scalar(item) for item in value) + "]"
    raise TypeError(f"Unsupported TOML value: {value!r}")


def _to_toml(raw: dict) -> str:
    scalars: list[str] = []
    tables: list[str] = []
    for key, value in raw.items():
        if value is None:
            continue
        if isinstance(value, dict):
            lines = [f"[{key}]"]
            for k, v in value.items():
                if v is not None:
                    lines.append(f"{k} = {_toml_scalar(v)}")
            tables.append("\n".join(lines))
        else:
            scalars.append(f"{key} = {_toml_scalar(value)}")
    parts: list[str] = []
    if scalars:
        parts.append("\n".join(scalars))
    parts.extend(tables)
    return ("\n\n".join(parts) + "\n") if parts else ""


@dataclass(frozen=True)
class _ConfiguredPlatform:
    id: str
    allowlist: list[str]
    allowlistKey: str


def _configured_platforms(raw: dict) -> list[_ConfiguredPlatform]:
    out: list[_ConfiguredPlatform] = []
    if raw.get("telegramBotToken"):
        out.append(_ConfiguredPlatform("telegram", list(raw.get("allowedChatIds") or []), "allowedChatIds"))
    if raw.get("slackBotToken") or raw.get("slackAppToken"):
        if not raw.get("slackBotToken") or not raw.get("slackAppToken"):
            raise ValueError("slack requires both slackBotToken (xoxb-…) and slackAppToken (xapp-…) in config.toml")
        out.append(_ConfiguredPlatform("slack", list(raw.get("allowedSlackChatIds") or []), "allowedSlackChatIds"))
    if raw.get("discordBotToken"):
        out.append(
            _ConfiguredPlatform("discord", list(raw.get("allowedDiscordChatIds") or []), "allowedDiscordChatIds")
        )
    if raw.get("matrixHomeserver") or raw.get("matrixAccessToken") or raw.get("matrixUserId"):
        if not raw.get("matrixHomeserver") or not raw.get("matrixAccessToken") or not raw.get("matrixUserId"):
            raise ValueError("matrix requires matrixHomeserver, matrixUserId and matrixAccessToken in config.toml")
        out.append(_ConfiguredPlatform("matrix", list(raw.get("allowedMatrixRoomIds") or []), "allowedMatrixRoomIds"))
    return out


def load_config() -> Config:
    """Read ``config.toml`` and fail closed on allow-lists."""
    path = STATE_DIR / "config.toml"
    raw = _raw_from_file()
    if not raw:
        raise ValueError(
            f"No {path} — create one with at least one chat platform token "
            "(telegramBotToken, slackBotToken+slackAppToken, discordBotToken, or "
            "matrixHomeserver+matrixUserId+matrixAccessToken) and a non-empty allow-list "
            "(or run ./install.sh to generate it)."
        )

    platforms = _configured_platforms(raw)
    if not platforms:
        raise ValueError(
            f"No chat platforms configured — set telegramBotToken, slackBotToken+slackAppToken, "
            f"discordBotToken, or matrixHomeserver+matrixUserId+matrixAccessToken in {path}."
        )
    # Fail closed: an empty allow-list must never mean "allow everyone". Every
    # allowed chat's session exposes shell/filesystem tools, so an empty list
    # would be unauthenticated remote code execution for anyone who finds the bot.
    for platform in platforms:
        if not platform.allowlist:
            raise ValueError(
                f"Set a non-empty {platform.allowlistKey} in {path} — refusing to start "
                f"{platform.id} without an allow-list."
            )

    return Config(
        telegramBotToken=raw.get("telegramBotToken"),
        allowedChatIds=[str(x) for x in (raw.get("allowedChatIds") or [])],
        allowedTelegramUserIds=[str(x) for x in (raw.get("allowedTelegramUserIds") or [])],
        slackBotToken=raw.get("slackBotToken"),
        slackAppToken=raw.get("slackAppToken"),
        allowedSlackChatIds=list(raw.get("allowedSlackChatIds") or []),
        discordBotToken=raw.get("discordBotToken"),
        allowedDiscordChatIds=list(raw.get("allowedDiscordChatIds") or []),
        matrixHomeserver=raw.get("matrixHomeserver"),
        matrixUserId=raw.get("matrixUserId"),
        matrixAccessToken=raw.get("matrixAccessToken"),
        allowedMatrixRoomIds=list(raw.get("allowedMatrixRoomIds") or []),
        model=_spec_or_none(raw.get("model")),
        planModel=_spec_or_none(raw.get("planModel")),
        actModel=_spec_or_none(raw.get("actModel")),
        piperVoice=raw.get("piperVoice"),
        whisperModel=raw.get("whisperModel"),
        allowedCommands=list(raw.get("allowedCommands") or []),
        workspace=raw.get("workspace"),
        kiwixUrl=raw.get("kiwixUrl"),
        kiwixBooks=[str(x) for x in (raw.get("kiwixBooks") or [])],
        kiwixLanguage=raw.get("kiwixLanguage"),
    )


def _spec_or_none(value: object) -> ModelSpec | None:
    if value is None:
        return None
    if isinstance(value, ModelSpec):
        return value
    if isinstance(value, dict):
        return ModelSpec(
            provider=value.get("provider", ""),
            id=value.get("id", ""),
            contextWindow=value.get("contextWindow"),
            maxTokens=value.get("maxTokens"),
        )
    raise ValueError(f"invalid model spec: {value!r}")


def update_config_file(mutate) -> None:
    """Read config.toml, apply ``mutate``, and write it back with 0600 perms."""
    ensure_state_dir()
    path = STATE_DIR / "config.toml"
    raw = _raw_from_file()
    mutate(raw)
    path.write_text(_to_toml(raw), encoding="utf-8")
    path.chmod(0o600)


def ensure_state_dir() -> None:
    """Create ``~/.gaia`` owner-only 0700.

    Everything inside — conversation logs, MEMORY.md, the FTS recall index,
    research dumps — routinely contains secrets users paste to the agent.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)


def set_model(config: Config, model: ModelSpec | None) -> None:
    """Set the default model: update in-memory config and persist it."""
    config.model = model
    update_config_file(lambda raw: raw.__setitem__("model", _spec_to_dict(model)))


def _spec_to_dict(spec: ModelSpec | None) -> dict | None:
    if spec is None:
        return None
    out: dict = {"provider": spec.provider, "id": spec.id}
    if spec.contextWindow is not None:
        out["contextWindow"] = spec.contextWindow
    if spec.maxTokens is not None:
        out["maxTokens"] = spec.maxTokens
    return out


state_dir = STATE_DIR
research_dir = RESEARCH_DIR


def with_state_dir(path: StateDirLike) -> None:
    """Rebind the module-level state directory (used by tests)."""
    global STATE_DIR, RESEARCH_DIR, state_dir, research_dir
    STATE_DIR = Path(path)
    RESEARCH_DIR = STATE_DIR / "research"
    state_dir = STATE_DIR
    research_dir = RESEARCH_DIR


StateDirLike = str | os.PathLike[str]
