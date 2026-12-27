"""HTTPS CONNECT proxy for the package's self-managed Chrome profile."""

import asyncio
import base64
import hmac
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from http.client import parse_headers
from io import BytesIO

import anyio
from anyio.abc import ByteStream, SocketAttribute
from anyio.streams.buffered import BufferedByteReceiveStream
from anyio.streams.tls import TLSStream

from .browser_transport import (
    BROWSER_HOST,
    _HEADER_LIMIT,
    _LOCAL,
    _TUNNEL_IDLE,
    _TUNNEL_LIMIT,
)

BROWSER_PROXY_USER = "lightnow"
_CONNECT_TIMEOUT = 5
_PAIRING_TIMEOUT = 20
_HEADER_END = b"\r\n\r\n"
_CHALLENGE = (
    "407 Proxy Authentication Required\r\n"
    'Proxy-Authenticate: Basic realm="LightNow Gateway"\r\n'
    "Content-Length: 0\r\nConnection: close"
)
_CLOSED_STREAM = (
    OSError,
    TimeoutError,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
    anyio.EndOfStream,
)
_INCOMPLETE_REQUEST = (*_CLOSED_STREAM, anyio.DelimiterNotFound, anyio.IncompleteRead)
_CERTIFICATE_REJECTION_ALERTS = {
    "SSLV3_ALERT_BAD_CERTIFICATE",
    "SSLV3_ALERT_CERTIFICATE_EXPIRED",
    "SSLV3_ALERT_CERTIFICATE_UNKNOWN",
    "SSLV3_ALERT_UNSUPPORTED_CERTIFICATE",
    "TLSV1_ALERT_UNKNOWN_CA",
}


@dataclass(frozen=True)
class ChromeProxy:
    port: int
    paired: asyncio.Event
    kernel_port: asyncio.Future[int]
    certificate_rejected: asyncio.Event
    connect_seen: asyncio.Event


def _admit_connect(header: bytes, expected: str) -> str:
    request_line, _, raw_headers = header.partition(b"\r\n")
    headers = parse_headers(BytesIO(raw_headers))
    if headers.defects or "Transfer-Encoding" in headers or "Content-Length" in headers:
        return "400 Bad Request\r\nContent-Length: 0\r\nConnection: close"
    authority = f"{BROWSER_HOST}:443"
    if request_line != f"CONNECT {authority} HTTP/1.1".encode() or headers.get_all("Host") != [authority]:
        return "403 Forbidden\r\nContent-Length: 0\r\nConnection: close"
    supplied = headers.get_all("Proxy-Authorization", [])
    if len(supplied) != 1 or not supplied[0].isascii() or not hmac.compare_digest(supplied[0], expected):
        return _CHALLENGE
    return "200 Connection Established"


async def _relay(browser: ByteStream, kernel: ByteStream) -> None:
    async with anyio.create_task_group() as tasks:

        async def copy(source: ByteStream, destination: ByteStream) -> None:
            try:
                while True:
                    with anyio.fail_after(_TUNNEL_IDLE):
                        await destination.send(await source.receive(64 * 1024))
            except _CLOSED_STREAM:
                pass
            finally:
                tasks.cancel_scope.cancel()

        tasks.start_soon(copy, browser, kernel)
        tasks.start_soon(copy, kernel, browser)


@asynccontextmanager
async def chrome_proxy(
    *, outer_tls: ssl.SSLContext, inner_tls: ssl.SSLContext, kernel_tls: ssl.SSLContext, pairing_code: str
) -> AsyncIterator[ChromeProxy]:
    """Pair Chrome over TLS and relay only to the independently pinned kernel."""
    expected = "Basic " + base64.b64encode(f"{BROWSER_PROXY_USER}:{pairing_code}".encode()).decode("ascii")
    paired = asyncio.Event()
    certificate_rejected = asyncio.Event()
    connect_seen = asyncio.Event()
    kernel_port: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    active = anyio.CapacityLimiter(_TUNNEL_LIMIT)

    async def connected(raw: ByteStream) -> None:
        async with raw:
            try:
                active.acquire_nowait()
            except anyio.WouldBlock:
                return
            outer = inner = None
            try:
                with anyio.fail_after(_CONNECT_TIMEOUT):
                    outer = await TLSStream.wrap(raw, server_side=True, ssl_context=outer_tls)
                    buffered = BufferedByteReceiveStream(outer)
                    header = await buffered.receive_until(_HEADER_END, _HEADER_LIMIT)
                    if buffered.buffer:
                        return
                    reply = _admit_connect(header + _HEADER_END, expected)
                    if reply == _CHALLENGE or reply == "200 Connection Established":
                        connect_seen.set()
                    await outer.send(f"HTTP/1.1 {reply}\r\n\r\n".encode())
                    if not reply.startswith("200 "):
                        return
                    inner = await TLSStream.wrap(outer, server_side=True, ssl_context=inner_tls)
                paired.set()
                with anyio.fail_after(_PAIRING_TIMEOUT):
                    upstream = await asyncio.shield(kernel_port)
                    kernel = await anyio.connect_tcp(
                        _LOCAL,
                        upstream,
                        ssl_context=kernel_tls,
                        tls_hostname=BROWSER_HOST,
                    )
                async with kernel:
                    await _relay(inner, kernel)
            except ssl.SSLError as error:
                if outer is None and getattr(error, "reason", None) in _CERTIFICATE_REJECTION_ALERTS:
                    certificate_rejected.set()
            except _INCOMPLETE_REQUEST:
                pass
            finally:
                tls = inner or outer
                if tls is not None:
                    with anyio.move_on_after(1, shield=True), suppress(*_CLOSED_STREAM):
                        await tls.aclose()
                active.release()

    async with await anyio.create_tcp_listener(local_host=_LOCAL) as listener:
        serving = asyncio.create_task(listener.serve(connected))
        try:
            yield ChromeProxy(
                port=listener.extra(SocketAttribute.local_port),
                paired=paired,
                kernel_port=kernel_port,
                certificate_rejected=certificate_rejected,
                connect_seen=connect_seen,
            )
        finally:
            serving.cancel()
            with suppress(asyncio.CancelledError):
                await serving
