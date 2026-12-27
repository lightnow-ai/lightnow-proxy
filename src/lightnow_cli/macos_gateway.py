"""Run the shared local proxy with the registered device's authority."""

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from lightnow_gateway.browser_transport import (
    BROWSER_HOST,
    PAC_PATH,
    browser_kernel_listener,
    browser_proxy,
)
from lightnow_gateway.transport_contract import CLAUDE_WEB_HOST

from .browser_kernel import resolve_browser_kernel
from .browser_setup import (
    BrowserSetup,
    available_browser_lease,
    browser_lease,
    private_directory,
    run_browser_session,
)
from .browser_trust import device_trust
from .native_setup import SetupClient, fail

_LEASE_TTL = timedelta(minutes=30)
_RENEW_BEFORE = timedelta(seconds=15)


async def serve_macos_proxy(
    setup: BrowserSetup,
    kernel: Path | None,
    port: int,
    ready: Callable[[str], None],
    *,
    claude_web: bool = False,
    chatgpt_web: bool = True,
) -> int:
    async def serve() -> int:
        if not setup.client.is_device_proxy:
            fail("BROWSER_LAUNCH_REQUIRES_MACOS_PROXY")
        if not chatgpt_web and not claude_web:
            fail("MACOS_PROXY_REQUIRES_BROWSER_TARGET")
        await setup.verify_session()
        with setup.lock():
            receipt = setup.read_receipt()
            if not receipt:
                fail("BROWSER_PROFILE_INCOMPLETE")
            trust = (
                {BROWSER_HOST: device_trust(setup.profile_dir, BROWSER_HOST)}
                if chatgpt_web
                else {}
            )
            if claude_web:
                trust[CLAUDE_WEB_HOST] = device_trust(
                    setup.profile_dir, CLAUDE_WEB_HOST
                )
            for identity in trust.values():
                private_directory(identity.directory)
            binary = await resolve_browser_kernel(setup.manager.config_dir, kernel)
            restore_text = setup.client == SetupClient.MACOS_PROXY
            active_kernels: dict[str, int] = {}
            async with browser_proxy(
                {host: partial(active_kernels.get, host) for host in trust}, port=port
            ) as active_port:
                while True:
                    await setup.verify_session()
                    if setup.read_receipt() != receipt:
                        fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
                    etag = await available_browser_lease(setup, receipt)
                    expiry = datetime.now(timezone.utc) + _LEASE_TTL
                    expires_at = expiry.isoformat(timespec="seconds").replace(
                        "+00:00", "Z"
                    )
                    async with browser_lease(
                        setup, receipt, etag, expires_at
                    ) as credential:
                        async with AsyncExitStack() as listeners:
                            ports = {}
                            for host, identity in trust.items():
                                ports[host] = await listeners.enter_async_context(
                                    browser_kernel_listener(
                                        binary=binary,
                                        gateway_origin=setup.binding()[
                                            "gateway_origin"
                                        ],
                                        credential=credential,
                                        server_certificate=identity.server_certificate,
                                        server_key=identity.server_key,
                                        device_scope=True,
                                        restore_text=restore_text,
                                        browser_host=host,
                                    )
                                )
                            active_kernels.update(ports)
                            try:
                                ready(f"http://127.0.0.1:{active_port}{PAC_PATH}")
                                remaining = (
                                    expiry - _RENEW_BEFORE - datetime.now(timezone.utc)
                                )
                                await asyncio.sleep(max(0, remaining.total_seconds()))
                            finally:
                                active_kernels.clear()

    return await run_browser_session(serve)
