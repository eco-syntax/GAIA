"""OS sandbox: start the agent with an empty filesystem view.

Ported from the original TypeScript gateway. The host home is invisible, and the only things
mounted in are the workspace (read-write) and the state directory (read-write:
memory, session logs, schedules, plans).

Modes:

* ``docker`` — the whole process tree is already a container
  (``GAIA_SANDBOX=docker`` is set in the image). Nothing to do here.
* ``bwrap`` — re-exec the gateway under bubblewrap: no daemon, no root.
* ``off`` — bare process. Only honored with ``--unsafe``.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from typing import Literal

from .config import state_dir

SandboxMode = Literal["docker", "bwrap", "off"]

UNSAFE_FLAG = "--unsafe"


def workspace_dir(config_workspace: str | None = None) -> Path:
    """The workspace directory: everything the agent may read and write."""
    raw = config_workspace or os.environ.get("GAIA_WORKSPACE") or str(Path.home() / "gaia-workspace")
    path = Path(raw).expanduser()
    return path.resolve()


def resolve_sandbox_mode(
    config_sandbox: str | None,
    unsafe_flag: bool,
) -> SandboxMode:
    """Resolve the effective sandbox mode without starting anything."""
    env_mode = os.environ.get("GAIA_SANDBOX")
    if env_mode == "docker":
        return "docker"
    if env_mode == "bwrap":
        return "bwrap"
    if unsafe_flag:
        return "off"
    if config_sandbox in ("off", "docker", "bwrap"):
        return config_sandbox  # type: ignore[return-value]
    return "bwrap" if shutil.which("bwrap") else "off"


def is_contained(mode: SandboxMode) -> bool:
    """True when the gateway is already running inside its sandbox."""
    return mode == "docker" or os.environ.get("GAIA_SANDBOX") == "bwrap"


# Environment variables that cross the sandbox boundary. Everything else the
# host exported (GH_TOKEN, AWS_SECRET_ACCESS_KEY, …) stays outside.
_ENV_PASSTHROUGH = (
    "TERM",
    "LANG",
    "LANGUAGE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "LLAMA_BASE_URL",
)


def _repo_root() -> Path:
    # gaia/sandbox.py → repo root is one level up from the package.
    return Path(__file__).resolve().parent.parent


async def enter_sandbox(mode: SandboxMode, workspace: Path, argv: list[str]) -> int:
    """Re-exec the current process under bubblewrap. Returns the child's exit code."""
    if mode != "bwrap" or is_contained(mode):
        return 0
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("sandbox mode bwrap requires bubblewrap — install it (e.g. `sudo apt install bubblewrap`)")

    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    Path(state_dir).mkdir(parents=True, exist_ok=True, mode=0o700)

    repo_root = _repo_root()
    python_prefix = Path(sys.prefix).resolve()
    python_bin_dir = Path(sys.executable).resolve().parent
    local_bin = Path.home() / ".local" / "bin"

    env: dict[str, str] = {
        "HOME": str(workspace),
        "PATH": f"{local_bin}:/usr/local/bin:/usr/bin:/bin" if local_bin.exists() else "/usr/local/bin:/usr/bin:/bin",
        "GAIA_SANDBOX": "bwrap",
        # Keep Tau's config dir out of the workspace; point it at the state dir.
        "TAU_HOME": str(Path(state_dir) / "agent"),
    }
    for key in _ENV_PASSTHROUGH:
        if key in os.environ:
            env[key] = os.environ[key]
    # Pin the resolved workspace + state dir across the re-exec.
    env["GAIA_WORKSPACE"] = str(workspace)
    env["GAIA_STATE"] = str(state_dir)
    for key, value in os.environ.items():
        if key.startswith("GAIA_"):
            env[key] = value

    args = [
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/home",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        str(repo_root),
        str(repo_root),
        "--ro-bind",
        str(python_prefix),
        str(python_prefix),
        "--ro-bind",
        str(python_bin_dir),
        str(python_bin_dir),
        *(["--ro-bind", str(local_bin), str(local_bin)] if local_bin.exists() else []),
        "--bind",
        str(workspace),
        str(workspace),
        "--bind",
        str(state_dir),
        str(state_dir),
        "--",
        sys.executable,
        *argv,
    ]
    process = await asyncio.create_subprocess_exec(bwrap, *args, cwd=str(workspace), env=env)
    return await process.wait()


def describe_sandbox(mode: SandboxMode, workspace: Path) -> str:
    """What the agent can and cannot see — printed at startup and shown by /status."""
    if mode == "docker":
        return f"docker container — host filesystem invisible except the mounted workspace ({workspace}) and the state volume"
    if mode == "bwrap":
        return f"bubblewrap — host home invisible; writable: {workspace} and {state_dir}"
    return "OFF — the agent sees the host filesystem it runs on"


__all__ = [
    "SandboxMode",
    "UNSAFE_FLAG",
    "workspace_dir",
    "resolve_sandbox_mode",
    "is_contained",
    "enter_sandbox",
    "describe_sandbox",
]
