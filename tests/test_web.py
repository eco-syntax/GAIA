"""Ported from the original TypeScript self-check: the bounded response reader."""

from __future__ import annotations

import httpx
import pytest
from gaia.net import HttpError, read_limited
from gaia.web import MAX_BODY_BYTES


async def test_content_length_over_cap_is_rejected() -> None:
    response = httpx.Response(200, headers={"content-length": str(MAX_BODY_BYTES + 1)}, content=b"A")
    with pytest.raises(HttpError, match="too large"):
        await read_limited(response, MAX_BODY_BYTES)


async def test_stream_past_cap_is_truncated() -> None:
    # A small declared Content-Length with a larger body exercises the
    # mid-stream cap (a stream without Content-Length behaves the same).
    response = httpx.Response(200, headers={"content-length": "10"}, content=b"A" * (MAX_BODY_BYTES + 4096))
    buf, truncated = await read_limited(response, MAX_BODY_BYTES)
    assert truncated
    assert len(buf) <= MAX_BODY_BYTES


async def test_normal_body_intact() -> None:
    response = httpx.Response(200, headers={"content-length": "5"}, content=b"AAAAA")
    buf, truncated = await read_limited(response, MAX_BODY_BYTES)
    assert not truncated
    assert buf == b"AAAAA"
