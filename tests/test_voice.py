"""Voice download regression: ``read_limited`` must be awaited on the STT path."""

from __future__ import annotations

import gaia.platforms.telegram as telegram
from gaia.platforms.telegram import TelegramPlatform


class _FakeResponse:
    status_code = 200
    headers = {"content-length": "8"}

    def __init__(self, content: bytes) -> None:
        self._content = content

    async def aiter_bytes(self):
        yield self._content

    async def aclose(self) -> None:
        return None


class _FakeClient:
    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *args) -> bool:
        return False

    async def get(self, *args, **kwargs) -> _FakeResponse:
        return _FakeResponse(b"OggSvoice")


async def test_get_voice_returns_downloaded_bytes(monkeypatch) -> None:
    async def fake_tg(token, method, body, signal=None):
        assert method == "getFile"
        return {"file_path": "voice/reply.ogg"}

    monkeypatch.setattr(telegram, "_tg", fake_tg)
    monkeypatch.setattr(telegram.httpx, "AsyncClient", _FakeClient)

    platform = TelegramPlatform("token", ["1"], [])
    assert await platform.get_voice("file-id") == b"OggSvoice"
