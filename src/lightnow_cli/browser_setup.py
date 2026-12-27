"""Prepare private browser profiles under the existing LightNow device binding."""

from __future__ import annotations

import asyncio
import errno
import os
import signal
import stat
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID, uuid4, uuid5

from filelock import FileLock

from lightnow_gateway.native_client import gateway_origin
from lightnow_gateway.transport_contract import CLAUDE_WEB_HOST
from lightnow_proxy.private_files import check_windows
from lightnow_proxy.registry import RegistryApiClient

from .browser_trust import (
    device_trust,
    firefox_nss_tools,
    install_firefox_trust,
    prepare_device_trust,
    prepare_existing_firefox_trust,
)
from .config import ConfigManager
from .native_setup import (
    NativeSetupError,
    SetupClient,
    credential_expiry,
    fail,
    issued_setup_credential,
    metadata,
    private_object,
    register_setup_client,
    stamp,
    uid,
    verify_setup_session,
)

MACOS_APPS = {
    SetupClient.CHROME: "Google Chrome.app/Contents/MacOS/Google Chrome",
    SetupClient.FIREFOX: "Firefox.app/Contents/MacOS/firefox",
}
BROWSER_LABELS = {
    SetupClient.CHROME: "Chrome",
    SetupClient.FIREFOX: "Firefox",
    SetupClient.MACOS_PROXY: "macOS network proxy",
    SetupClient.WINDOWS_PROXY: "Windows network proxy",
}
FIREFOX_INITIAL_PREFS = b'user_pref("browser.startup.homepage", "about:blank");\n'
FIREFOX_EXISTING_PROFILE_STATE = "existing-firefox"


def installed_browsers(
    app_directories: tuple[Path, ...] | None = None,
) -> dict[SetupClient, Path]:
    if sys.platform != "darwin":
        return {}
    if app_directories is None:
        app_directories = (Path("/Applications"), Path.home() / "Applications")
    found = {}
    for client, relative in MACOS_APPS.items():
        for directory in app_directories:
            executable = directory / relative
            if executable.is_file() and os.access(executable, os.X_OK):
                found[client] = executable
                break
    return found


def private_directory(path: Path, *, create: bool = False) -> None:
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        fail("BROWSER_PROFILE_INCOMPLETE")
    check_windows(path, directory=True)
    if os.name != "nt" and (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        fail("UNSAFE_BROWSER_PROFILE_PATH")


@contextmanager
def firefox_profile_lock(directory: Path) -> Iterator[None]:
    """Use Gecko's macOS advisory profile lock without removing its marker."""
    import fcntl

    private_directory(directory)
    marker = directory / ".parentlock"
    if (
        any(os.path.lexists(directory / name) for name in ("parent.lock", "lock"))
        or marker.is_symlink()
    ):
        fail("UNSUPPORTED_FIREFOX_PROFILE_LOCK")
    fd = os.open(marker, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            fail("UNSUPPORTED_FIREFOX_PROFILE_LOCK")
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN}:
                fail("FIREFOX_PROFILE_IN_USE")
            raise
        yield
    finally:
        os.close(fd)


async def run_browser_session(operation: Callable[[], Awaitable[int]]) -> int:
    # asyncio.run handles Ctrl+C on Windows. Proactor has no Unix signal handlers.
    if os.name == "nt":
        return await operation()
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    previous = signal.getsignal(signal.SIGTERM)
    assert task is not None
    interrupted = False

    def terminate() -> None:
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            task.cancel()

    loop.add_signal_handler(signal.SIGTERM, terminate)
    try:
        return await operation()
    except asyncio.CancelledError:
        if interrupted:
            return 128 + signal.SIGTERM
        raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signal.signal(signal.SIGTERM, previous)


@dataclass(frozen=True)
class BrowserSetup:
    registry: RegistryApiClient
    installation_id: str
    session_id: str
    expected_user: str
    tenant_id: str
    gateway: str
    gateway_id: str
    manager: ConfigManager
    client: SetupClient

    @property
    def client_instance(self) -> UUID:
        # Distinguish browsers and workspaces, including homonymous Test and
        # production workspaces selected by different named sessions.
        return uuid5(
            UUID(self.installation_id),
            f"ai-gateway:{self.client}:{self.session_id}:{uid(self.tenant_id)}",
        )

    @property
    def profiles_dir(self) -> Path:
        return self.manager.config_dir / "browser-profiles"

    @property
    def profile_dir(self) -> Path:
        return self.profiles_dir / f"{self.client}-{self.client_instance.hex}"

    @property
    def user_data_dir(self) -> Path:
        return self.profile_dir / "browser"

    @property
    def receipt_path(self) -> Path:
        return self.profile_dir / "lightnow-ai.json"

    def binding(self) -> dict[str, str]:
        return {
            "client": str(self.client),
            "session_id": self.session_id,
            "issuer": self.registry.config.expected_issuer or "",
            "subject": self.registry.config.expected_subject or "",
            "registry_url": str(self.registry.config.base_url),
            "scope_type": "tenant",
            "tenant_identifier": uid(self.tenant_id),
            "gateway_origin": str(gateway_origin(self.gateway)).rstrip("/"),
            "gateway_id": self.gateway_id,
        }

    async def verify_session(self) -> None:
        if not self.client.is_browser or sys.platform != (
            "win32" if self.client == SetupClient.WINDOWS_PROXY else "darwin"
        ):
            fail("BROWSER_SETUP_UNSUPPORTED")
        await verify_setup_session(
            self.registry,
            self.session_id,
            self.expected_user,
            self.tenant_id,
            self.gateway_id,
        )

    def lock(self, *, create: bool = False) -> FileLock:
        private_directory(self.manager.config_dir)
        private_directory(self.profiles_dir, create=create)
        lock_path = self.profile_dir.with_suffix(".lock")
        check_windows(lock_path)
        if os.name != "nt" and (
            lock_path.is_symlink()
            or lock_path.exists()
            and (not lock_path.is_file() or lock_path.stat().st_uid != os.getuid())
        ):
            fail("UNSAFE_BROWSER_PROFILE_PATH")
        return FileLock(str(lock_path), timeout=10)

    def read_receipt(self) -> dict[str, Any]:
        if not (self.profile_dir.exists() or self.profile_dir.is_symlink()):
            return {}
        private_directory(self.profile_dir)
        receipt, _ = private_object(self.receipt_path)
        states: tuple[str, ...] = ("prepared",)
        if self.client == SetupClient.FIREFOX:
            states += (FIREFOX_EXISTING_PROFILE_STATE,)
        if (
            set(receipt)
            != {
                "version",
                "state",
                "binding",
                "device_id",
                "runtime_client_id",
                "user_id",
                "scope_id",
            }
            or type(receipt["version"]) is not int
            or receipt["version"] != 1
            or receipt["state"] not in states
            or receipt["binding"] != self.binding()
        ):
            fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
        for key in ("device_id", "runtime_client_id", "user_id", "scope_id"):
            uid(receipt[key])
        return receipt

    def initialize_preferences(self, directory: Path) -> None:
        private_directory(directory, create=True)
        if self.client == SetupClient.CHROME:
            default = directory / "Default"
            private_directory(default, create=True)
            path = default / "Preferences"
            if path.is_symlink() or path.exists() and not path.is_file():
                fail("UNSAFE_BROWSER_PROFILE_PATH")
            if not path.exists():
                self.manager._atomic_write_json(path, {"profile": {"name": "LightNow"}})
        else:
            path = directory / "user.js"
            if path.is_symlink() or path.exists() and not path.is_file():
                fail("UNSAFE_BROWSER_PROFILE_PATH")
            if not path.exists():
                if (directory.parent / "transport").exists():
                    fail("FIREFOX_PROFILE_PREFERENCES_CHANGED")
                self.manager._atomic_write_bytes(path, FIREFOX_INITIAL_PREFS)

    async def configure(
        self,
        *,
        device_name: str | None = None,
        prepare_firefox_trust: bool = False,
        firefox_enrollment_password: bytes | None = None,
        prepare_claude_web: bool = False,
    ) -> str:
        existing_firefox = firefox_enrollment_password is not None
        if (
            prepare_firefox_trust or existing_firefox
        ) and self.client != SetupClient.FIREFOX:
            fail("BROWSER_TRUST_REQUIRES_FIREFOX")
        if existing_firefox and prepare_firefox_trust:
            fail("FIREFOX_ENROLLMENT_MODE_CONFLICT")
        if prepare_claude_web and not self.client.is_device_proxy:
            fail("CLAUDE_WEB_REQUIRES_MACOS_PROXY")
        if firefox_enrollment_password is not None and not (
            8 <= len(firefox_enrollment_password) <= 1024
        ):
            fail("INVALID_FIREFOX_ENROLLMENT_PASSWORD")
        await self.verify_session()
        if not self.client.is_device_proxy and self.client not in installed_browsers():
            fail("BROWSER_NOT_INSTALLED")
        nss = firefox_nss_tools() if prepare_firefox_trust else None
        binding = self.binding()
        state = FIREFOX_EXISTING_PROFILE_STATE if existing_firefox else "prepared"
        with self.lock(create=True):
            receipt = self.read_receipt()
            if receipt and receipt["state"] != state:
                fail("FIREFOX_ENROLLMENT_MODE_CONFLICT")
            if receipt and firefox_enrollment_password is not None:
                prepare_existing_firefox_trust(
                    self.profile_dir, firefox_enrollment_password
                )
            device, client, user, label = await register_setup_client(
                self.registry,
                self.installation_id,
                str(self.client_instance),
                self.client,
                device_name,
                expected_client=receipt.get("runtime_client_id"),
            )
            value, _ = await self.registry.ai_client_credential("GET", device, client)
            details = metadata(value, device, client, receipt.get("scope_id"), user)
            if (
                details["credential"] is not None
                and details["credential"]["revoked_at"] is None
            ):
                fail("BROWSER_PROFILE_CREDENTIAL_CONFLICT")
            expected = {
                "version": 1,
                "state": state,
                "binding": binding,
                "device_id": device,
                "runtime_client_id": client,
                "user_id": user,
                "scope_id": uid(details["scope_id"]),
            }
            if self.read_receipt() != receipt:
                fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
            if receipt:
                if receipt != expected:
                    fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
                if self.client.is_device_proxy:
                    private_directory(self.profile_dir / "transport")
                elif firefox_enrollment_password is None:
                    self.initialize_preferences(self.user_data_dir)
            else:
                with tempfile.TemporaryDirectory(
                    prefix=".profile-", dir=self.profiles_dir
                ) as stage_dir:
                    stage = Path(stage_dir) / "profile"
                    private_directory(stage, create=True)
                    if self.client.is_device_proxy:
                        prepare_device_trust(stage)
                    elif firefox_enrollment_password is None:
                        self.initialize_preferences(stage / "browser")
                    else:
                        prepare_existing_firefox_trust(
                            stage, firefox_enrollment_password
                        )
                    self.manager._atomic_write_json(
                        stage / "lightnow-ai.json", expected
                    )
                    if self.profile_dir.exists() or self.profile_dir.is_symlink():
                        fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
                    stage.rename(self.profile_dir)
            if nss is not None:
                with firefox_profile_lock(self.user_data_dir):
                    install_firefox_trust(self.profile_dir, self.user_data_dir, nss)
            if prepare_claude_web:
                trust = device_trust(self.profile_dir, CLAUDE_WEB_HOST)
                if os.path.lexists(trust.directory):
                    private_directory(trust.directory)
                else:
                    with tempfile.TemporaryDirectory(
                        prefix=".claude-web-", dir=self.profile_dir
                    ) as temporary:
                        prepared = prepare_device_trust(
                            Path(temporary), browser_host=CLAUDE_WEB_HOST
                        )
                        prepared.directory.rename(trust.directory)
        return label

    async def revoke(self) -> None:
        await self.verify_session()
        with self.lock():
            receipt = self.read_receipt()
            if not receipt:
                return
            device, client, user, scope = (
                receipt[key]
                for key in ("device_id", "runtime_client_id", "user_id", "scope_id")
            )
            value, _ = await self.registry.ai_client_credential("GET", device, client)
            details = metadata(value, device, client, scope, user)
            if (
                details["credential"] is not None
                and details["credential"]["revoked_at"] is None
            ):
                fail("BROWSER_PROFILE_CREDENTIAL_CONFLICT")
            if self.read_receipt() != receipt:
                fail("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
            # Keep browser-owned cookies, history and preferences. Only the
            # package's selected slot is detached.
            self.profile_dir.rename(
                self.profiles_dir / f"retired-{self.profile_dir.name}-{uuid4().hex}"
            )


async def available_browser_lease(setup: BrowserSetup, receipt: dict[str, Any]) -> str:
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
    return etag


@asynccontextmanager
async def browser_lease(
    setup: BrowserSetup, receipt: dict[str, Any], etag: str, expires_at: str
) -> AsyncIterator[str]:
    device, client, user, scope = (
        receipt[key]
        for key in ("device_id", "runtime_client_id", "user_id", "scope_id")
    )
    expires_at = credential_expiry(expires_at)
    issued, issued_etag = await setup.registry.ai_client_credential(
        "PUT", device, client, etag=etag, expires_at=expires_at
    )
    try:
        credential, _ = issued_setup_credential(
            issued, device, client, scope, user, setup.gateway_id, expires_at
        )
        yield credential
    finally:
        try:
            await setup.registry.ai_client_credential(
                "DELETE", device, client, etag=issued_etag
            )
        except Exception:
            raise NativeSetupError("BROWSER_PROFILE_REVOCATION_FAILED") from None
