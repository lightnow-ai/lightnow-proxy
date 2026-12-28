"""Prepare and launch the Gateway-owned, self-managed Chrome profile."""

import asyncio
import os
import secrets
import socket
import stat
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from lightnow_gateway.browser_transport import (
    browser_kernel_listener,
    browser_pac_data_url,
)
from lightnow_gateway.chrome_proxy import BROWSER_PROXY_USER, ChromeProxy, chrome_proxy

from .browser_kernel import resolve_browser_kernel
from .browser_setup import (
    BrowserSetup,
    browser_lease,
    installed_browsers,
    private_directory,
    run_browser_session,
)
from .browser_trust import ChromeTrust, chrome_trust
from .native_setup import SetupClient, fail, metadata, stamp

_CERTIFICATE_MANAGER = "chrome://certificate-manager/localcerts/usercerts"
_CHROME_REQUIREMENT = 'anchor apple generic and identifier "com.google.Chrome" and certificate leaf[subject.OU] = "EQHXZ8M8AV"'


def _verified_chrome() -> Path:
    executable = installed_browsers().get(SetupClient.CHROME)
    if executable is None:
        fail("BROWSER_NOT_INSTALLED")
    import pwd

    executable = executable.resolve(strict=True)
    preferences = Path("/Library/Managed Preferences")
    enrollment = Path("/Library/Google/Chrome")
    enrollment_cache = (
        Path.home() / "Library/Application Support/Google/Chrome Cloud Enrollment"
    )
    if any(
        os.path.lexists(path)
        for path in (
            preferences / "com.google.Chrome.plist",
            preferences / pwd.getpwuid(os.getuid()).pw_name / "com.google.Chrome.plist",
            enrollment / "CloudManagementEnrollmentToken",
            enrollment / "CloudManagementEnrollmentOptions",
            enrollment_cache,
        )
    ):
        fail("CHROME_MANAGED_PROFILE_REQUIRES_ADMIN_SETUP")
    try:
        enrolled = subprocess.run(
            ["/usr/bin/profiles", "status", "-type", "enrollment"],
            capture_output=True,
            timeout=5,
            check=True,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout.splitlines()
        if b"MDM enrollment: No" not in enrolled:
            fail("CHROME_MANAGED_PROFILE_REQUIRES_ADMIN_SETUP")
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--verify",
                "--deep",
                "--strict",
                "--requirement",
                _CHROME_REQUIREMENT,
                str(executable.parents[2]),
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        fail("CHROME_APP_VERIFICATION_FAILED")
    return executable


def _chrome_profile_pid(directory: Path) -> int | None:
    """Observe Chromium's macOS process singleton without modifying it."""
    marker = directory / "SingletonLock"
    try:
        info = marker.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
        fail("CHROME_PROFILE_LOCK_UNAVAILABLE")
    host, _, pid = os.readlink(marker).rpartition("-")
    if (
        host != socket.gethostname()
        or not pid.isascii()
        or not pid.isdecimal()
        or not 1 < int(pid) < 2**31
    ):
        fail("CHROME_PROFILE_LOCK_UNAVAILABLE")
    value = int(pid)
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        fail("CHROME_PROFILE_LOCK_UNAVAILABLE")
    return value


@asynccontextmanager
async def _owned_chrome(
    executable: Path, directory: Path, port: int, start_page: str
) -> AsyncIterator[asyncio.subprocess.Process]:
    private_directory(directory)
    if _chrome_profile_pid(directory) is not None:
        fail("CHROME_PROFILE_IN_USE")
    # Keep certificate setup offline until the user imports the profile CA.
    proxy_arg = (
        f"--proxy-server=https://127.0.0.1:{port}"
        if start_page == _CERTIFICATE_MANAGER
        else f"--proxy-pac-url={browser_pac_data_url(port, https_proxy=True)}"
    )
    process = await asyncio.create_subprocess_exec(
        str(executable),
        f"--user-data-dir={directory}",
        proxy_arg,
        "--no-first-run",
        "--new-window",
        start_page,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env={"HOME": str(Path.home()), "PATH": os.defpath},
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(8):
            while process.returncode is None:
                active = _chrome_profile_pid(directory)
                if active not in {None, process.pid}:
                    fail("CHROME_PROFILE_IN_USE")
                if active == process.pid:
                    break
                await asyncio.sleep(0.05)
            else:
                fail("CHROME_PROFILE_PROCESS_UNAVAILABLE")
        yield process
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()


def _setup_trust(setup: BrowserSetup, *, prepare: bool = False) -> ChromeTrust:
    if not setup.read_receipt():
        fail("CHROME_PROFILE_TRUST_REQUIRED")
    private_directory(setup.user_data_dir)
    if _chrome_profile_pid(setup.user_data_dir) is not None:
        fail("CHROME_PROFILE_IN_USE")
    return chrome_trust(setup.profile_dir, prepare=prepare)


async def open_chrome_trust(
    setup: BrowserSetup, guide: Callable[[Path, str], None]
) -> int:
    async def open_window() -> int:
        await setup.verify_session()
        if setup.client != SetupClient.CHROME:
            fail("BROWSER_TRUST_REQUIRES_CHROME")
        executable = _verified_chrome()
        with setup.lock():
            trust = _setup_trust(setup, prepare=True)
            outer, inner, kernel_tls = trust.contexts()
            # Keep Chrome offline while it displays its own certificate manager.
            async with chrome_proxy(
                outer_tls=outer,
                inner_tls=inner,
                kernel_tls=kernel_tls,
                pairing_code=secrets.token_urlsafe(24),
            ) as proxy:
                async with _owned_chrome(
                    executable, setup.user_data_dir, proxy.port, _CERTIFICATE_MANAGER
                ) as process:
                    guide(trust.public_ca, trust.fingerprint)
                    return await process.wait()

    return await run_browser_session(open_window)


async def _wait_for_pairing(
    process: asyncio.subprocess.Process, proxy: ChromeProxy, expires: datetime
) -> None:
    remaining = (expires - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    handshake = asyncio.create_task(proxy.paired.wait())
    exit_status = asyncio.create_task(process.wait())
    try:
        done, _ = await asyncio.wait(
            (handshake, exit_status),
            timeout=min(remaining, 120),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if exit_status in done or process.returncode is not None:
            fail("CHROME_PROFILE_PROCESS_UNAVAILABLE")
        if handshake not in done:
            if proxy.certificate_rejected.is_set() and not proxy.connect_seen.is_set():
                fail("CHROME_PROFILE_PROXY_CERTIFICATE_REJECTED")
            fail("CHROME_PROFILE_TRUST_OR_PAIRING_REQUIRED")
    finally:
        for task in (handshake, exit_status):
            task.cancel()
        await asyncio.gather(handshake, exit_status, return_exceptions=True)


async def launch_chrome(
    setup: BrowserSetup,
    kernel: Path | None,
    expires_at: str,
    pair: Callable[[str, str], None],
) -> int:
    return await run_browser_session(
        lambda: _launch_chrome(setup, kernel, expires_at, pair)
    )


async def _launch_chrome(
    setup: BrowserSetup,
    kernel: Path | None,
    expires_at: str,
    pair: Callable[[str, str], None],
) -> int:
    await setup.verify_session()
    if setup.client != SetupClient.CHROME:
        fail("BROWSER_LAUNCH_REQUIRES_CHROME")
    expiry = stamp(expires_at)
    if expiry <= datetime.now(timezone.utc):
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    executable = _verified_chrome()
    with setup.lock():
        trust = _setup_trust(setup)
        receipt = setup.read_receipt()
        outer, inner, kernel_tls = trust.contexts()
        device, client, user, scope = (
            receipt[key]
            for key in ("device_id", "runtime_client_id", "user_id", "scope_id")
        )
        value, etag = await setup.registry.ai_client_credential("GET", device, client)
        current = metadata(value, device, client, scope, user)["credential"]
        if current is not None and current["gateway_id"] != setup.gateway_id:
            fail("CREDENTIAL_GATEWAY_MISMATCH")
        if (
            current is not None
            and current["revoked_at"] is None
            and stamp(current["expires_at"]) > datetime.now(timezone.utc)
        ):
            fail("BROWSER_PROFILE_CREDENTIAL_CONFLICT")
        binary = await resolve_browser_kernel(setup.manager.config_dir, kernel)
        code = secrets.token_urlsafe(24)
        async with chrome_proxy(
            outer_tls=outer,
            inner_tls=inner,
            kernel_tls=kernel_tls,
            pairing_code=code,
        ) as proxy:
            # Never hand a provider URL to a Chrome singleton that we did not start.
            async with _owned_chrome(
                executable, setup.user_data_dir, proxy.port, "about:blank"
            ) as process:
                pair(BROWSER_PROXY_USER, code)
                await _wait_for_pairing(process, proxy, expiry)
                if expiry <= datetime.now(timezone.utc):
                    fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
                if setup.read_receipt() != receipt:
                    fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
                async with browser_lease(
                    setup, receipt, etag, expires_at
                ) as credential:
                    async with browser_kernel_listener(
                        binary=binary,
                        gateway_origin=setup.binding()["gateway_origin"],
                        credential=credential,
                        server_certificate=trust.directory / "server.pem",
                        server_key=trust.directory / "server.key",
                        profile_client_ca=trust.directory / "client-ca.pem",
                        profile_client_certificate=trust.directory / "client.pem",
                    ) as port:
                        if process.returncode is not None:
                            return process.returncode
                        proxy.kernel_port.set_result(port)
                        try:
                            return await asyncio.wait_for(
                                process.wait(),
                                (expiry - datetime.now(timezone.utc)).total_seconds(),
                            )
                        except TimeoutError:
                            return 0
