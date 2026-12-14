"""Shared network helpers: transient-error detection + retry with backoff.

Ported from the original TypeScript gateway. ``httpx`` honors ``HTTP(S)_PROXY``/``NO_PROXY`` via
``trust_env``, mirroring the undici ``EnvHttpProxyAgent`` the TypeScript gateway
installed at startup.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

RETRYABLE_CODES = {
    "ECONNRESET",
    "ECONNREFUSED",
    "EPIPE",
    "ETIMEDOUT",
    "EAI_AGAIN",
    "ENOTFOUND",
    "ENETUNREACH",
    "EHOSTUNREACH",
    "UND_ERR_CONNECT_TIMEOUT",
    "UND_ERR_SOCKET",
    "UND_ERR_CLOSED",
    "UND_ERR_HEADERS_TIMEOUT",
    "UND_ERR_BODY_TIMEOUT",
    "ConnectError",
    "ConnectTimeout",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "RemoteProtocolError",
    "ReadError",
    "WriteError",
}

DEFAULT_TIMEOUT = httpx.Timeout(60.0, connect=30.0)
MAX_BODY_BYTES = 512 * 1024


class HttpError(Exception):
    """An HTTP failure carrying the status and any ``Retry-After`` hint."""

    def __init__(self, message: str, *, status: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = status
        self.retry_after = retry_after


def deepest_cause(err: BaseException) -> BaseException:
    """Walk ``err.__cause__``/``__context__`` for the deepest reason.

    httpx nests the real network reason behind ``ConnectError`` etc.; the outer
    message alone says little.
    """
    seen: set[int] = set()
    current: BaseException = err
    for _ in range(6):
        if id(current) in seen:
            break
        seen.add(id(current))
        nxt = current.__cause__ or current.__context__
        if nxt is None:
            return current
        current = nxt
    return current


def error_code(err: BaseException | None) -> str | None:
    """Walk the error/cause chain for a transport error code."""
    current: BaseException | None = err
    for _ in range(6):
        if current is None:
            return None
        code = getattr(current, "code", None) or getattr(current, "error_code", None)
        if isinstance(code, str):
            return code
        current = current.__cause__ or current.__context__
    return None


def is_transient(err: BaseException) -> bool:
    code = error_code(err)
    if code and code in RETRYABLE_CODES:
        return True
    status = getattr(err, "error_code", None) or getattr(err, "status", None)
    if status == 429:
        return True
    if isinstance(status, int) and status >= 500:
        return True
    if isinstance(err, (httpx.TransportError, httpx.TimeoutException)):
        return True
    message = str(err).lower()
    return any(token in message for token in ("fetch failed", "terminated", "other side closed", "socket hang up"))


def is_aborted(signal: asyncio.Event | None) -> bool:
    return signal is not None and signal.is_set()


async def sleep(ms: float, signal: asyncio.Event | None = None) -> None:
    """Sleep for ``ms`` milliseconds, waking early on shutdown."""
    if is_aborted(signal):
        return
    loop = asyncio.get_running_loop()
    sleep_task = loop.create_task(asyncio.sleep(ms / 1000))
    if signal is None:
        await sleep_task
        return
    abort_task = loop.create_task(signal.wait())
    _, pending = await asyncio.wait({sleep_task, abort_task}, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()


async def retry(
    label: str,
    fn: Callable[[], Awaitable[Any]],
    signal: asyncio.Event | None = None,
    attempts: int = 4,
) -> Any:
    """Retry a network operation on transient failures with backoff."""
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except BaseException as err:  # noqa: BLE001 - re-raised below
            last = err
            if is_aborted(signal) or not is_transient(err) or attempt == attempts - 1:
                raise
            retry_after = getattr(err, "retry_after", None)
            delay = (retry_after * 1000 if retry_after else 400 * 2**attempt) + random.random() * 200
            label_code = error_code(err) or "unknown"
            print(f"{label}: transient network error ({label_code}), retrying in {round(delay)}ms")
            await sleep(delay, signal)
    assert last is not None
    raise last


async def request_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    form: dict[str, str] | None = None,
    files: Any = None,
    params: dict[str, Any] | None = None,
    label: str = "fetch",
    signal: asyncio.Event | None = None,
    timeout: httpx.Timeout | float | None = None,
    follow_redirects: bool = True,
) -> Any:
    """HTTP request + JSON decode + retry on transient failures. Non-2xx raises."""

    async def once() -> Any:
        async with httpx.AsyncClient(trust_env=True, follow_redirects=follow_redirects) as client:
            response = await client.request(
                method,
                url,
                headers=headers,
                json=json_body,
                data=form,
                files=files,
                params=params,
                timeout=timeout or DEFAULT_TIMEOUT,
            )
        if response.status_code < 200 or response.status_code >= 300:
            retry_after_header = response.headers.get("retry-after")
            retry_after = float(retry_after_header) if retry_after_header else None
            raise HttpError(
                f"{label}: HTTP {response.status_code}", status=response.status_code, retry_after=retry_after
            )
        if not response.content:
            return None
        return response.json()

    return await retry(label, once, signal)


async def read_limited(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Drain a response body with a hard byte cap.

    Rejects up-front when ``Content-Length`` exceeds the cap and stops
    mid-stream once hit, so an attacker-controlled multi-GB page can neither
    OOM the process nor fill the state disk.
    """
    declared = response.headers.get("content-length")
    if declared:
        try:
            n = int(declared)
        except ValueError:
            n = -1
        if n > max_bytes:
            await response.aclose()
            raise HttpError(f"response too large: {n} bytes (limit {max_bytes})")

    chunks: list[bytes] = []
    size = 0
    truncated = False
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > max_bytes:
            truncated = True
            break
        chunks.append(chunk)
    await response.aclose()
    return b"".join(chunks), truncated


__all__ = [
    "RETRYABLE_CODES",
    "MAX_BODY_BYTES",
    "HttpError",
    "deepest_cause",
    "error_code",
    "is_transient",
    "is_aborted",
    "sleep",
    "retry",
    "request_json",
    "read_limited",
    "DEFAULT_TIMEOUT",
]
