"""Local STT via whisper.cpp.

Ported from the original TypeScript gateway. Incoming voices arrive as OGG/Opus; whisper.cpp
wants 16 kHz mono WAV, so ffmpeg converts first. The binary is ``whisper-cli``
on upstream whisper.cpp builds, ``whisper`` on some distro packages.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

BIN_CANDIDATES = ("whisper-cli", "whisper")
STT_TIMEOUT_S = 300


def find_bin() -> str | None:
    for name in BIN_CANDIDATES:
        if shutil.which(name):
            return name
    return None


async def transcribe(ogg: bytes, model_path: str) -> str:
    binary = find_bin()
    if not binary:
        raise RuntimeError("whisper.cpp binary not found (need whisper-cli or whisper on PATH)")
    tmp = Path(tempfile.mkdtemp(prefix="gaia-stt-"))
    try:
        ogg_path = tmp / "in.ogg"
        wav = tmp / "in.wav"
        ogg_path.write_bytes(ogg)
        conv = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-i",
            str(ogg_path),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(wav),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await conv.wait()
        if conv.returncode != 0:
            raise RuntimeError("ffmpeg failed to decode the voice note")
        # -nt: no timestamps, -np: no progress spam
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-m",
            model_path,
            "-f",
            str(wav),
            "-nt",
            "-np",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=STT_TIMEOUT_S)
        if proc.returncode != 0:
            raise RuntimeError(f"{binary} exited {proc.returncode}")
        return " ".join(stdout.decode("utf-8", "replace").split()).strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def stt_available(model_path: str) -> bool:
    """Check binary + model availability once at startup."""
    return find_bin() is not None and Path(model_path).exists()


__all__ = ["transcribe", "stt_available", "find_bin"]
