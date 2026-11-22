"""Local TTS via piper.

Ported from the original TypeScript gateway. ``voice_path`` is a ``.onnx`` voice model; requires
the ``piper`` binary on PATH. Piper emits WAV; Telegram voices want OGG/Opus, so
we convert with ffmpeg when available and fall back to sending WAV.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

PIPER_TIMEOUT_S = 120


async def synthesize(text: str, voice_path: str) -> tuple[bytes, str]:
    """Return ``(audio_bytes, mime)`` for the spoken ``text``."""
    tmp = Path(tempfile.mkdtemp(prefix="gaia-tts-"))
    wav = tmp / "out.wav"
    try:
        proc = await asyncio.create_subprocess_exec(
            "piper",
            "--model",
            voice_path,
            "--output_file",
            str(wav),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(text[:4000].encode()), timeout=PIPER_TIMEOUT_S)
        if proc.returncode != 0:
            raise RuntimeError(f"piper exited {proc.returncode}: {stderr.decode('utf-8', 'replace')[:200]}")
        ogg = tmp / "out.ogg"
        if shutil.which("ffmpeg"):
            conv = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-i",
                str(wav),
                "-c:a",
                "libopus",
                "-b:a",
                "32k",
                str(ogg),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await conv.wait()
            if conv.returncode == 0 and ogg.exists():
                return ogg.read_bytes(), "audio/ogg"
        return wav.read_bytes(), "audio/wav"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def tts_available(voice_path: str) -> bool:
    """Check piper + voice model availability once at startup."""
    return shutil.which("piper") is not None and Path(voice_path).exists()


__all__ = ["synthesize", "tts_available"]
