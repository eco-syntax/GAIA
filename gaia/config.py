"""Gateway configuration: file + environment loading, allow-list validation.

Ported from the original the original TypeScript gateway. ``GAIA_STATE`` points the registry
and state at a temp dir instead of the live ``~/.gaia`` (tests rely on this).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .platform import ChatRef

STATE_DIR = Path(os.environ.get("GAIA_STATE") or (Path.home() / ".gaia"))
RESEARCH_DIR = STATE_DIR / "research"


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
    sandbox: Literal["auto", "bwrap", "docker", "off"] | None = None


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_model_spec(value: str, prev: ModelSpec | None) -> ModelSpec:
    """Parse ``provider/id``; a bare id is ambiguous once catalogs mix providers."""
    slash = value.find("/")
    if slash <= 0 or slash == len(value) - 1:
        raise ValueError(f'GAIA model env var must be "provider/id" (e.g. llama.cpp/qwen3-8b), got "{value}"')
    spec = ModelSpec(provider=value[:slash], id=value[slash + 1 :])
    if prev is not None:
        spec.contextWindow = prev.contextWindow
        spec.maxTokens = prev.maxTokens
    return spec


# Environment overrides for container installs: tokens and allow-lists come from
# an env file outside the container, never from a file the agent could read.
_ENV_OVERRIDES: dict[str, object] = {
    "GAIA_TELEGRAM_BOT_TOKEN": ("telegramBotToken", "str"),
    "GAIA_ALLOWED_CHAT_IDS": ("allowedChatIds", "list"),
    "GAIA_ALLOWED_TELEGRAM_USER_IDS": ("allowedTelegramUserIds", "list"),
    "GAIA_SLACK_BOT_TOKEN": ("slackBotToken", "str"),
    "GAIA_SLACK_APP_TOKEN": ("slackAppToken", "str"),
    "GAIA_ALLOWED_SLACK_CHAT_IDS": ("allowedSlackChatIds", "list"),
    "GAIA_DISCORD_BOT_TOKEN": ("discordBotToken", "str"),
    "GAIA_ALLOWED_DISCORD_CHAT_IDS": ("allowedDiscordChatIds", "list"),
    "GAIA_MATRIX_HOMESERVER": ("matrixHomeserver", "str"),
    "GAIA_MATRIX_USER_ID": ("matrixUserId", "str"),
    "GAIA_MATRIX_ACCESS_TOKEN": ("matrixAccessToken", "str"),
    "GAIA_ALLOWED_MATRIX_ROOM_IDS": ("allowedMatrixRoomIds", "list"),
    "GAIA_MODEL": ("model", "model"),
    "GAIA_PLAN_MODEL": ("planModel", "model"),
    "GAIA_ACT_MODEL": ("actModel", "model"),
    "GAIA_WORKSPACE": ("workspace", "str"),
    "GAIA_SANDBOX": ("sandbox", "str"),
    "GAIA_PIPER_VOICE": ("piperVoice", "str"),
    "GAIA_WHISPER_MODEL": ("whisperModel", "str"),
}


def _raw_from_file() -> dict:
    path = STATE_DIR / "config.json"
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not parse {path}: {exc}") from exc


def _apply_env_overrides(raw: dict) -> None:
    for key, (attr, kind) in _ENV_OVERRIDES.items():
        value = os.environ.get(key)
        if value is None or value == "":
            continue
        if kind == "list":
            raw[attr] = _split(value)
        elif kind == "model":
            raw[attr] = _parse_model_spec(value, raw.get(attr))
        elif kind == "str":
            raw[attr] = value
    # Legacy env keys used by the original gateway's docs.
    if os.environ.get("GAIA_ALLOWED_CHAT_IDS") and "allowedChatIds" not in raw:
        raw["allowedChatIds"] = _split(os.environ["GAIA_ALLOWED_CHAT_IDS"])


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
            raise ValueError("slack requires both slackBotToken (xoxb-…) and slackAppToken (xapp-…) in config.json")
        out.append(_ConfiguredPlatform("slack", list(raw.get("allowedSlackChatIds") or []), "allowedSlackChatIds"))
    if raw.get("discordBotToken"):
        out.append(
            _ConfiguredPlatform("discord", list(raw.get("allowedDiscordChatIds") or []), "allowedDiscordChatIds")
        )
    if raw.get("matrixHomeserver") or raw.get("matrixAccessToken") or raw.get("matrixUserId"):
        if not raw.get("matrixHomeserver") or not raw.get("matrixAccessToken") or not raw.get("matrixUserId"):
            raise ValueError("matrix requires matrixHomeserver, matrixUserId and matrixAccessToken in config.json")
        out.append(_ConfiguredPlatform("matrix", list(raw.get("allowedMatrixRoomIds") or []), "allowedMatrixRoomIds"))
    return out


def load_config() -> Config:
    """Read the config file, apply env overrides, and fail closed on allow-lists."""
    path = STATE_DIR / "config.json"
    try:
        raw = _raw_from_file()
    except ValueError:
        raise
    if not raw:
        # Container installs have no config.json: everything arrives via env.
        _apply_env_overrides(raw)
        if not raw:
            raise ValueError(
                f"No {path} and no GAIA_* environment variables — create one with at least one chat "
                "platform token (telegramBotToken, slackBotToken+slackAppToken, discordBotToken, or "
                "matrixHomeserver+matrixUserId+matrixAccessToken) and a non-empty allow-list, or set "
                "GAIA_TELEGRAM_BOT_TOKEN / GAIA_ALLOWED_CHAT_IDS in the environment."
            )
    else:
        _apply_env_overrides(raw)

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
        sandbox=raw.get("sandbox"),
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
    """Read config.json, apply ``mutate``, and write it back with 0600 perms."""
    path = STATE_DIR / "config.json"
    raw = json.loads(path.read_text("utf-8"))
    mutate(raw)
    path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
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
