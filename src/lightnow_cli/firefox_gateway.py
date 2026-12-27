"""Launch an owned Firefox profile with its authenticated local Gateway."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import stat
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lightnow_gateway.browser_transport import (
    BROWSER_HOST,
    browser_pac,
    browser_transport,
)

from .browser_kernel import resolve_browser_kernel
from .browser_setup import (
    FIREFOX_EXISTING_PROFILE_STATE,
    FIREFOX_INITIAL_PREFS,
    BrowserSetup,
    available_browser_lease,
    browser_lease,
    firefox_profile_lock,
    installed_browsers,
    private_directory,
    run_browser_session,
)
from .browser_trust import FirefoxTrust, firefox_nss_tools, install_firefox_trust
from .native_setup import SetupClient, fail, stamp

_FIREFOX_REQUIREMENT = (
    'anchor apple generic and identifier "org.mozilla.firefox" '
    'and certificate leaf[subject.OU] = "43AQ936H96"'
)
_PAC_PORT = re.compile(rb"\A// LightNow Gateway proxy: ([0-9]{4,5})\n")


def firefox_gateway_pac_url(port: int) -> str:
    # The PAC is available from the profile itself even when the broker has
    # stopped. The managed hostname has exactly one proxy and no DIRECT entry.
    return (
        "data:application/x-ns-proxy-autoconfig;base64,"
        + base64.b64encode(browser_pac(port)).decode()
    )


def firefox_gateway_preferences(port: int) -> bytes:
    return (
        f"// LightNow Gateway proxy: {port}\n".encode()
        + FIREFOX_INITIAL_PREFS
        + (
            'user_pref("network.proxy.type", 2);\n'
            f'user_pref("network.proxy.autoconfig_url", {json.dumps(firefox_gateway_pac_url(port))});\n'
            'user_pref("network.proxy.failover_direct", false);\n'
            'user_pref("security.default_personal_cert", "Select Automatically");\n'
            'user_pref("security.enterprise_roots.enabled", false);\n'
            'user_pref("security.certerrors.mitm.auto_enable_enterprise_roots", false);\n'
        ).encode()
    )


def _read_owned_preferences(path: Path) -> bytes:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_size > 8192
    ):
        fail("UNSAFE_FIREFOX_PROFILE_PREFERENCES")
    body = path.read_bytes()
    if body != FIREFOX_INITIAL_PREFS:
        previous = _PAC_PORT.match(body)
        if previous is None or body != firefox_gateway_preferences(
            int(previous.group(1))
        ):
            fail("FIREFOX_PROFILE_PREFERENCES_CHANGED")
    return body


def _verified_firefox() -> Path:
    executable = installed_browsers().get(SetupClient.FIREFOX)
    if executable is None:
        fail("BROWSER_NOT_INSTALLED")
    import pwd

    executable = executable.resolve(strict=True)
    app = executable.parents[2]
    managed = Path("/Library/Managed Preferences")
    if any(
        os.path.lexists(path)
        for path in (
            app / "Contents/Resources/distribution/policies.json",
            app / "Contents/MacOS/distribution/policies.json",
            managed / "org.mozilla.firefox.plist",
            managed / pwd.getpwuid(os.getuid()).pw_name / "org.mozilla.firefox.plist",
            Path("/etc/firefox/policies/policies.json"),
        )
    ):
        fail("FIREFOX_MANAGED_PROFILE_REQUIRES_ADMIN_SETUP")
    try:
        enrollment = subprocess.run(
            ["/usr/bin/profiles", "status", "-type", "enrollment"],
            capture_output=True,
            timeout=5,
            check=True,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout.splitlines()
        if b"MDM enrollment: No" not in enrollment:
            fail("FIREFOX_MANAGED_PROFILE_REQUIRES_ADMIN_SETUP")
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--verify",
                "--deep",
                "--strict",
                "--requirement",
                _FIREFOX_REQUIREMENT,
                str(app),
            ],
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        fail("FIREFOX_APP_VERIFICATION_FAILED")
    return executable


async def _start_firefox(
    executable: Path, directory: Path, expires_at: datetime
) -> int:
    if expires_at <= datetime.now(timezone.utc):
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    process = await asyncio.create_subprocess_exec(
        str(executable),
        "--new-instance",
        "--profile",
        str(directory),
        f"https://{BROWSER_HOST}/",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env={"HOME": str(Path.home()), "PATH": os.defpath},
        start_new_session=True,
    )
    try:
        return await asyncio.wait_for(
            process.wait(), (expires_at - datetime.now(timezone.utc)).total_seconds()
        )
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


async def launch_firefox(
    setup: BrowserSetup, kernel: Path | None, expires_at: str
) -> int:
    return await run_browser_session(lambda: _launch_firefox(setup, kernel, expires_at))


@asynccontextmanager
async def _firefox_connection(
    setup: BrowserSetup,
    receipt: dict[str, Any],
    trust: FirefoxTrust,
    kernel: Path | None,
    expires_at: str,
    *,
    proxy_port: int | None = None,
) -> AsyncIterator[int]:
    etag = await available_browser_lease(setup, receipt)
    binary = await resolve_browser_kernel(setup.manager.config_dir, kernel)
    if stamp(expires_at) <= datetime.now(timezone.utc):
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    if setup.read_receipt() != receipt:
        fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
    async with browser_lease(setup, receipt, etag, expires_at) as credential:
        async with browser_transport(
            binary=binary,
            gateway_origin=setup.binding()["gateway_origin"],
            credential=credential,
            server_certificate=trust.server_certificate,
            server_key=trust.server_key,
            profile_client_ca=trust.profile_client_ca,
            profile_client_certificate=trust.client_certificate,
            proxy_port=proxy_port,
        ) as port:
            yield port


async def serve_firefox(
    setup: BrowserSetup,
    kernel: Path | None,
    expires_at: str,
    port: int,
    ready: Callable[[str], None],
) -> int:
    """Run the scoped proxy for an already provisioned Firefox identity."""

    async def serve() -> int:
        if setup.client != SetupClient.FIREFOX:
            fail("BROWSER_LAUNCH_REQUIRES_FIREFOX")
        expiry = stamp(expires_at)
        if expiry <= datetime.now(timezone.utc):
            fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
        await setup.verify_session()
        with setup.lock():
            receipt = setup.read_receipt()
            trust = FirefoxTrust(setup.profile_dir / "transport")
            if not receipt or not trust.directory.is_dir():
                fail("FIREFOX_PROFILE_TRUST_REQUIRED")
            private_directory(trust.directory)
            async with _firefox_connection(
                setup, receipt, trust, kernel, expires_at, proxy_port=port
            ) as active_port:
                ready(firefox_gateway_pac_url(active_port))
                await asyncio.sleep(
                    max(0, (expiry - datetime.now(timezone.utc)).total_seconds())
                )
        return 0

    return await run_browser_session(serve)


async def _launch_firefox(
    setup: BrowserSetup, kernel: Path | None, expires_at: str
) -> int:
    await setup.verify_session()
    if setup.client != SetupClient.FIREFOX:
        fail("BROWSER_LAUNCH_REQUIRES_FIREFOX")
    expiry = stamp(expires_at)
    if expiry <= datetime.now(timezone.utc):
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    executable = _verified_firefox()
    with setup.lock(), ExitStack() as gecko:
        receipt = setup.read_receipt()
        if not receipt or not (setup.profile_dir / "transport").is_dir():
            fail("FIREFOX_PROFILE_TRUST_REQUIRED")
        if receipt["state"] == FIREFOX_EXISTING_PROFILE_STATE:
            fail("FIREFOX_EXISTING_PROFILE_REQUIRES_LISTENER")
        nss_tools = firefox_nss_tools()
        private_directory(setup.user_data_dir)
        gecko.enter_context(firefox_profile_lock(setup.user_data_dir))
        trust = install_firefox_trust(setup.profile_dir, setup.user_data_dir, nss_tools)
        prefs = setup.user_data_dir / "user.js"
        prior = _read_owned_preferences(prefs)
        async with _firefox_connection(
            setup, receipt, trust, kernel, expires_at
        ) as port:
            if (
                setup.read_receipt() != receipt
                or _read_owned_preferences(prefs) != prior
            ):
                fail("FIREFOX_PROFILE_PREFERENCES_CHANGED")
            # Keep the owned profile's managed hostname behind the local proxy.
            setup.manager._atomic_write_bytes(prefs, firefox_gateway_preferences(port))
            # Firefox must acquire its own lock on the same file at launch.
            gecko.close()
            return await _start_firefox(executable, setup.user_data_dir, expiry)
