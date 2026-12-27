"""Local transport for enrolled browser profiles and network proxies."""

import asyncio
import base64
import json
import os
import socket
import ssl
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from http.client import parse_headers
from io import BytesIO
from lightnow_proxy.private_files import check_windows
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from typing import Any

from .browser_kernel import verify_browser_kernel
from .browser_routes import AttachmentBinding, browser_routes
from .transport_contract import (
    BROWSER_HOST, CLAUDE_WEB_HOST, LIGHTNOW_AI_CREDENTIAL, MANAGED_HEADER, PRIVATE_HEADERS, endpoint_origin,
)

_BROWSER_HOSTS = {BROWSER_HOST, CLAUDE_WEB_HOST}
PAC_PATH = "/lightnow-browser.pac"
_LOCAL = "127.0.0.1"
_HEADER_LIMIT = 8192
_BROWSER_HTTP2_HEADER_LIMIT = 32 * 1024
_TUNNEL_IDLE = 40
_TUNNEL_LIMIT = 32
_HEADER_SLOTS = 32


def _valid_port(port: int) -> bool:
    return type(port) is int and 1024 <= port <= 65535


def _client_certificate_pem(path: Path) -> str:
    # Emit one canonical leaf for the native TLS identity comparison.
    try:
        with path.open("rb") as certificate:
            pem = certificate.read(16385).decode("ascii").strip()
        if len(pem) > 16384 or pem.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError
        leaf = ssl.PEM_cert_to_DER_cert(pem)
        canonical_pem = ssl.DER_cert_to_PEM_cert(leaf)
        if not leaf or "".join(pem.split()) != "".join(canonical_pem.split()):
            raise ValueError
        return canonical_pem
    except (OSError, ValueError):
        raise ValueError("Invalid browser TLS client certificate") from None


def kernel_configuration(
    *,
    port: int,
    gateway_origin: str,
    credential: str,
    server_certificate: Path,
    server_key: Path,
    profile_client_ca: Path | None = None,
    profile_client_certificate: Path | None = None,
    device_scope: bool = False,
    restore_text: bool = False,
    browser_host: str = BROWSER_HOST,
    attachment: AttachmentBinding | None = None,
) -> dict[str, Any]:
    """Build a private kernel configuration for an enrolled profile or device.

    Profile listeners authenticate the exact client leaf. Device listeners
    represent traffic from the enrolled device, scoped to TCP loopback.
    """
    tls_paths = (server_certificate, server_key)
    if browser_host not in _BROWSER_HOSTS or (browser_host != BROWSER_HOST and not device_scope):
        raise ValueError("Invalid browser destination")
    if device_scope:
        if profile_client_ca is not None or profile_client_certificate is not None:
            raise ValueError("Device listeners do not take a profile identity")
    else:
        if profile_client_ca is None or profile_client_certificate is None:
            raise ValueError("A profile identity is required")
        tls_paths += (profile_client_ca, profile_client_certificate)
    if not _valid_port(port) or not endpoint_origin(gateway_origin):
        raise ValueError("Invalid browser gateway binding")
    if type(credential) is not str or LIGHTNOW_AI_CREDENTIAL.fullmatch(credential) is None:
        raise ValueError("Invalid browser gateway credential")
    for path in tls_paths:
        check_windows(path)
    if (
        len(set(tls_paths)) != len(tls_paths)
        or any(not path.is_absolute() or path.is_symlink() or not path.is_file() for path in tls_paths)
        or os.name != "nt" and (
            server_key.stat().st_uid != os.getuid() or S_IMODE(server_key.stat().st_mode) & 0o077
        )
    ):
        raise ValueError("Invalid browser TLS paths")
    listener = {
        "hostname": browser_host,
        "protocol": "HTTPS",
        "tls": {"cert": str(server_certificate), "key": str(server_key), "minTLSVersion": "TLS_V1_2"},
    }
    if not device_scope:
        assert profile_client_certificate is not None
        profile_certificate = json.dumps(_client_certificate_pem(profile_client_certificate))
        listener["tls"]["root"] = str(profile_client_ca)
        listener["authorization"] = {"rules": [f"source.certificate.replace('\\r', '') == {profile_certificate}"]}

    if (device_scope or restore_text) != (attachment is not None):
        raise ValueError("Invalid browser attachment scope")
    gateway_host = gateway_origin.removeprefix("https://")
    routes = browser_routes(
        browser_host, gateway_host, credential, attachment, restore_text=restore_text, device_scope=device_scope
    )
    return {
        "config": {
            "adminAddr": "off",
            "statsAddr": "off",
            "readinessAddr": "off",
            "sensitiveHeaders": [MANAGED_HEADER, *PRIVATE_HEADERS, "x-local-proof", "authorization", "cookie", "set-cookie"],
            "logging": {"filter": "false"},
        },
        # Signed-in requests combine native cookies, credentials and provider
        # proof headers. Bound their aggregate size on this mTLS listener.
        "frontendPolicies": {"http": {"http2MaxHeaderSize": _BROWSER_HTTP2_HEADER_LIMIT}},
        "gateways": {
            "browser": {
                "port": port,
                "bindAddress": _LOCAL,
                "listeners": [listener],
            },
        },
        "routes": routes,
    }


def browser_pac(port: int, *, https_proxy: bool = False, hosts: tuple[str, ...] = (BROWSER_HOST,)) -> bytes:
    if not _valid_port(port) or not hosts or not _BROWSER_HOSTS.issuperset(hosts):
        raise ValueError("Invalid browser proxy port")
    proxy_type = "HTTPS" if https_proxy else "PROXY"
    match = " || ".join(f"name === {json.dumps(host)}" for host in hosts)
    return (
        'function FindProxyForURL(url, host) {\n'
        '  var name = host.toLowerCase();\n'
        '  if (name.charAt(name.length - 1) === ".") name = name.slice(0, -1);\n'
        f'  return {match} ? "{proxy_type} {_LOCAL}:{port}" : "DIRECT";\n'
        '}\n'
    ).encode()


def browser_pac_data_url(port: int, *, https_proxy: bool = False) -> str:
    pac = base64.b64encode(browser_pac(port, https_proxy=https_proxy)).decode("ascii")
    return f"data:application/x-ns-proxy-autoconfig;base64,{pac}"


async def _reply(writer: asyncio.StreamWriter, status: str, *, pac: bytes = b"") -> None:
    if pac:
        headers = (
            "Content-Type: application/x-ns-proxy-autoconfig\r\n"
            f"Content-Length: {len(pac)}\r\nCache-Control: no-store\r\nConnection: close\r\n"
        )
    else:
        headers = "" if status.startswith("200 ") else "Content-Length: 0\r\nConnection: close\r\n"
    writer.write(f"HTTP/1.1 {status}\r\n{headers}\r\n".encode() + pac)
    await writer.drain()


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await asyncio.wait_for(reader.read(64 * 1024), _TUNNEL_IDLE):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), _TUNNEL_IDLE)


async def _tunnel(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    kernel_port: int,
) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.wait_for(asyncio.open_connection(_LOCAL, kernel_port), 3)
    except (OSError, TimeoutError):
        await _reply(writer, "502 Bad Gateway")
        return
    try:
        await _reply(writer, "200 Connection Established")
        pumps = {
            asyncio.create_task(_copy(reader, upstream_writer)),
            asyncio.create_task(_copy(upstream_reader, writer)),
        }
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
    finally:
        upstream_writer.close()


async def _request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    ports: Mapping[str, int | Callable[[], int | None]],
    proxy_port: int,
    tunnels: asyncio.Semaphore,
) -> None:
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
        request_line, _, raw_headers = header.partition(b"\r\n")
        headers = parse_headers(BytesIO(raw_headers))
        hosts = headers.get_all("Host", [])
        if (
            headers.defects
            or len(hosts) != 1
            or headers.get_all("Transfer-Encoding")
            or headers.get_all("Content-Length")
        ):
            await _reply(writer, "400 Bad Request")
        elif request_line == f"GET {PAC_PATH} HTTP/1.1".encode() and hosts == [f"{_LOCAL}:{proxy_port}"]:
            await _reply(writer, "200 OK", pac=browser_pac(proxy_port, hosts=tuple(ports)))
        else:
            for host, kernel_port in ports.items():
                authority = f"{host}:443"
                if request_line == f"CONNECT {authority} HTTP/1.1".encode() and hosts == [authority]:
                    target_port = kernel_port() if callable(kernel_port) else kernel_port
                    if not _valid_port(target_port) or tunnels.locked():
                        await _reply(writer, "503 Service Unavailable")
                    else:
                        async with tunnels:
                            await _tunnel(reader, writer, target_port)
                    return
            await _reply(writer, "403 Forbidden")
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        writer.close()


@asynccontextmanager
async def browser_proxy(
    ports: Mapping[str, int | Callable[[], int | None]], *, port: int | None = None,
) -> AsyncIterator[int]:
    """Serve the PAC and tunnel only to a currently authorized local listener."""
    ports = dict(ports)
    if (not ports or not _BROWSER_HOSTS.issuperset(ports) or (port is not None and not _valid_port(port))
            or any(not callable(value) and not _valid_port(value) for value in ports.values())):
        raise ValueError("Invalid browser proxy port")
    # Chrome fetches the PAC concurrently while existing tunnels are still open.
    # Bound incoming headers separately so a saturated proxy can still serve it.
    tunnels = asyncio.Semaphore(_TUNNEL_LIMIT)
    active: set[asyncio.Task[None]] = set()
    proxy_port = 0

    def request(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(active) >= _TUNNEL_LIMIT + _HEADER_SLOTS:
            writer.close()
            return
        task = asyncio.create_task(_request(reader, writer, ports, proxy_port, tunnels))
        active.add(task)
        task.add_done_callback(active.discard)

    server = await asyncio.start_server(request, _LOCAL, port or 0, limit=_HEADER_LIMIT, start_serving=False)
    proxy_port = server.sockets[0].getsockname()[1]
    await server.start_serving()
    try:
        yield proxy_port
    finally:
        server.close()
        # Python 3.12+ waits for open tunnels in wait_closed().
        for task in tuple(active):
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        await server.wait_closed()


async def _wait_ready(process: asyncio.subprocess.Process, address: Path) -> None:
    async with asyncio.timeout(8):
        while process.returncode is None:
            try:
                reader, writer = await asyncio.open_unix_connection(str(address))
            except OSError:
                await asyncio.sleep(0.05)
                continue
            try:
                writer.write(b"GET /healthz/ready HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                await writer.drain()
                if (await reader.readline()).startswith(b"HTTP/1.1 200 "):
                    return
            finally:
                writer.close()
            await asyncio.sleep(0.05)
    raise RuntimeError("The browser transport kernel did not start")


async def _wait_device_tls(
    process: asyncio.subprocess.Process, port: int, host: str, certificate: Path
) -> None:
    """Windows has no asyncio Unix sockets. Authenticate the actual listener before publishing its port."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(certificate))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    expected = ssl.PEM_cert_to_DER_cert(certificate.read_text(encoding="ascii"))
    async with asyncio.timeout(15):
        while process.returncode is None:
            try:
                _, writer = await asyncio.open_connection(_LOCAL, port, ssl=context, server_hostname=host)
            except ConnectionRefusedError:
                await asyncio.sleep(0.1)
                continue
            try:
                if writer.get_extra_info("ssl_object").getpeercert(binary_form=True) != expected:
                    raise ssl.SSLError("Unexpected browser listener certificate")
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()
            if process.returncode is None:
                return
    raise RuntimeError("The browser transport kernel did not start")


@asynccontextmanager
async def browser_kernel_listener(
    *,
    binary: Path,
    gateway_origin: str,
    credential: str,
    server_certificate: Path,
    server_key: Path,
    profile_client_ca: Path | None = None,
    profile_client_certificate: Path | None = None,
    device_scope: bool = False,
    restore_text: bool = False,
    browser_host: str = BROWSER_HOST,
) -> AsyncIterator[int]:
    """Run the pinned kernel on a private loopback listener."""
    executable = verify_browser_kernel(binary)
    with socket.socket() as reservation:
        reservation.bind((_LOCAL, 0))
        kernel_port = reservation.getsockname()[1]
    async with AsyncExitStack() as services:
        temporary = services.enter_context(TemporaryDirectory(prefix="ln-browser-"))
        workspace = Path(temporary)
        check_windows(workspace, directory=True)
        readiness = workspace / "ready.sock"
        attachment = None
        if browser_host == BROWSER_HOST and (device_scope or restore_text):
            from .chatgpt_attachments import exchange_listener

            attachment = await services.enter_async_context(
                exchange_listener(gateway_origin, credential, restore_text=restore_text)
            )
        if browser_host == CLAUDE_WEB_HOST and device_scope:
            if restore_text:
                from .claude_exchange import exchange_listener as attachment_listener
            else:
                from .browser_attachments import attachment_listener

            attachment = await services.enter_async_context(attachment_listener(gateway_origin, credential))
        configuration = kernel_configuration(
            attachment=attachment,
            restore_text=restore_text,
            port=kernel_port,
            gateway_origin=gateway_origin,
            credential=credential,
            server_certificate=server_certificate,
            server_key=server_key,
            profile_client_ca=profile_client_ca,
            profile_client_certificate=profile_client_certificate,
            device_scope=device_scope,
            browser_host=browser_host,
        )
        env = {"PATH": os.defpath}
        if os.name == "nt":
            if not device_scope:
                raise ValueError("Windows requires a device browser connection")
            env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(workspace), TMP=str(workspace))
        else:
            configuration["config"]["readinessAddr"] = f"unix:{readiness}"
        path = workspace / "kernel.json"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
            check_windows(path)
            json.dump(configuration, output)
        process = await asyncio.create_subprocess_exec(
            str(executable), "-f", str(path), cwd=workspace,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        try:
            if os.name == "nt":
                await _wait_device_tls(process, kernel_port, browser_host, server_certificate)
            else:
                await _wait_ready(process, readiness)
            yield kernel_port
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()


@asynccontextmanager
async def browser_transport(
    *,
    binary: Path,
    gateway_origin: str,
    credential: str,
    server_certificate: Path,
    server_key: Path,
    profile_client_ca: Path | None = None,
    profile_client_certificate: Path | None = None,
    device_scope: bool = False,
    restore_text: bool = False,
    proxy_port: int | None = None,
    browser_host: str = BROWSER_HOST,
) -> AsyncIterator[int]:
    """Start the pass-through CONNECT relay for an enrolled browser or device."""
    async with browser_kernel_listener(
        binary=binary,
        gateway_origin=gateway_origin,
        credential=credential,
        server_certificate=server_certificate,
        server_key=server_key,
        profile_client_ca=profile_client_ca,
        profile_client_certificate=profile_client_certificate,
        device_scope=device_scope,
        restore_text=restore_text,
        browser_host=browser_host,
    ) as kernel_port:
        async with browser_proxy({browser_host: kernel_port}, port=proxy_port) as active_port:
            yield active_port
