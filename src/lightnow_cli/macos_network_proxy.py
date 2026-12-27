"""Use the reviewed native helper; never authorize OS writes per CLI operation."""

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

import httpx
from filelock import FileLock, Timeout

from .browser_setup import private_directory
from .config import config_manager
from .native_setup import fail, private_object

APP = Path("/Applications/LightNow Gateway Helper.app")
LOCAL_APP = Path(
    "/Library/PrivilegedHelperTools/ai.lightnow.gateway/LightNow Gateway Helper.app"
)
MANAGER = "Contents/MacOS/LightNowGatewayManager"
CONTROLLER = "Contents/Helpers/LightNowGatewayController"
DAEMON = "Contents/Helpers/LightNowGatewayDaemon"
SIGNING_TEAM = "R9V76QGC64"


@contextmanager
def lifecycle_operation() -> Iterator[None]:
    """Keep listener changes and their native routing operation together."""
    private_directory(config_manager.config_dir)
    lock_path = config_manager.config_dir / "gateway-lifecycle.lock"
    if (
        lock_path.is_symlink()
        or lock_path.exists()
        and (not lock_path.is_file() or lock_path.stat().st_uid != os.getuid())
    ):
        fail("MACOS_PROXY_HELPER_INSTALLATION_INVALID")
    try:
        with FileLock(str(lock_path), mode=0o600, timeout=0):
            yield
    except Timeout:
        fail("MACOS_PROXY_LIFECYCLE_BUSY")


def _record_path() -> Path:
    if sys.platform != "darwin":
        fail("MACOS_PROXY_HELPER_REQUIRES_MACOS")
    private_directory(config_manager.config_dir)
    return config_manager.config_dir / "gateway-helper.json"


def _run(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        arguments, capture_output=True, text=True, timeout=40, check=False
    )


def _signature(path: Path) -> tuple[str, str | None, bool]:
    result = _run("/usr/bin/codesign", "-d", "--verbose=4", str(path))
    match = re.search(r"^CDHash=([a-f0-9]{40,64})$", result.stderr, re.MULTILINE)
    if result.returncode or match is None:
        fail("MACOS_PROXY_HELPER_SIGNATURE_INVALID")
    team = re.search(r"^TeamIdentifier=([A-Z0-9]{10})$", result.stderr, re.MULTILINE)
    developer_id = bool(
        re.search(r"^Authority=Developer ID Application:", result.stderr, re.MULTILINE)
    )
    return match[1], team[1] if team else None, developer_id


def _verify_app(app: Path) -> dict:
    if app.is_symlink() or not app.is_dir():
        fail("MACOS_PROXY_HELPER_APP_INVALID")
    result = _run("/usr/bin/codesign", "--verify", "--deep", "--strict", str(app))
    if result.returncode:
        fail("MACOS_PROXY_HELPER_SIGNATURE_INVALID")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if (
        not isinstance(info, dict)
        or info.get("CFBundleIdentifier") != "ai.lightnow.gateway.manager"
        or info.get("CFBundleExecutable") != "LightNowGatewayManager"
    ):
        fail("MACOS_PROXY_HELPER_APP_INVALID")
    identities = {}
    developer_id = True
    teams = set()
    for role, relative in (
        ("manager", MANAGER),
        ("controller", CONTROLLER),
        ("daemon", DAEMON),
    ):
        path = app / relative
        if path.is_symlink() or not path.is_file():
            fail("MACOS_PROXY_HELPER_APP_INVALID")
        identity, team, production = _signature(path)
        identities[role] = identity
        teams.add(team)
        developer_id &= production
    if len(teams) != 1:
        fail("MACOS_PROXY_HELPER_SIGNATURE_INVALID")
    return {
        "identities": identities,
        "team_id": teams.pop(),
        "developer_id": developer_id,
    }


def _require_notarized(app: Path, verified: dict) -> None:
    if not verified["developer_id"]:
        fail("MACOS_PROXY_HELPER_DEVELOPER_ID_REQUIRED")
    if verified["team_id"] != SIGNING_TEAM:
        fail("MACOS_PROXY_HELPER_UNEXPECTED_PUBLISHER")
    result = _run(
        "/usr/bin/codesign",
        "--verify",
        "--deep",
        "--strict",
        "--check-notarization",
        str(app),
    )
    if result.returncode:
        fail("MACOS_PROXY_HELPER_NOTARIZATION_REQUIRED")


def _command(app: Path, binary: str, *arguments: str, privileged: bool = False) -> dict:
    if privileged:
        # Only explicit local installation/removal uses sudo. The terminal owns
        # its password input; it is never captured, stored or sent to the helper.
        if not sys.stdin.isatty():
            fail("MACOS_PROXY_HELPER_INTERACTIVE_SETUP_REQUIRED")
        result = subprocess.run(
            ["/usr/bin/sudo", "--", str(app / binary), *arguments],
            stdout=subprocess.PIPE,
            text=True,
            timeout=180,
            check=False,
        )
    else:
        result = _run(str(app / binary), *arguments)
    try:
        value = json.loads(result.stdout)
    except ValueError:
        fail("MACOS_PROXY_HELPER_REPLY_INVALID")
    if not isinstance(value, dict):
        fail("MACOS_PROXY_HELPER_REPLY_INVALID")
    if result.returncode or value.get("error"):
        code = value.get("error")
        fail(
            code
            if isinstance(code, str) and re.fullmatch(r"MACOS_PROXY_[A-Z_]{1,80}", code)
            else "MACOS_PROXY_HELPER_UNAVAILABLE"
        )
    if not isinstance(value.get("status"), str):
        fail("MACOS_PROXY_HELPER_REPLY_INVALID")
    return value


def _installed() -> dict:
    record, raw = private_object(_record_path())
    if raw is None:
        fail("MACOS_PROXY_HELPER_NOT_INSTALLED")
    if (
        set(record)
        != {"version", "mode", "identities", "team_id", "developer_id", "notarized"}
        or record["version"] != 1
        or record["mode"] not in ("local", "managed")
        or record["team_id"] is not None
        and (
            not isinstance(record["team_id"], str)
            or re.fullmatch(r"[A-Z0-9]{10}", record["team_id"]) is None
        )
        or type(record["developer_id"]) is not bool
        or record["mode"] == "managed"
        and (
            record["notarized"] is not True
            or record["team_id"] != SIGNING_TEAM
            or not record["developer_id"]
        )
        or record["mode"] == "local"
        and record["notarized"] is not False
        or not isinstance(record["identities"], dict)
        or set(record["identities"]) != {"manager", "controller", "daemon"}
        or not all(
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40,64}", value)
            for value in record["identities"].values()
        )
    ):
        fail("MACOS_PROXY_HELPER_INSTALLATION_INVALID")
    # Notarization is assessed at installation. Daily stop must also work
    # offline, so bind the exact signed code rather than requiring an online
    # Apple assessment on every command.
    if _verify_app(_app(record)) != {
        key: record[key] for key in ("identities", "team_id", "developer_id")
    }:
        fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
    return record


def _app(record: dict) -> Path:
    return LOCAL_APP if record["mode"] == "local" else APP


def helper_status() -> str:
    if not os.path.lexists(config_manager.config_dir):
        return "not_installed"
    if not _record_path().exists():
        return "not_installed"
    record = _installed()
    app = _app(record)
    value = _command(app, MANAGER, "service-status").get("status")
    if not isinstance(value, str) or value not in {
        "ready",
        "requires_approval",
        "not_registered",
        "not_found",
        "unknown",
    }:
        fail("MACOS_PROXY_HELPER_REPLY_INVALID")
    if value == "ready":
        reply = _command(app, CONTROLLER, "idle")
        if type(reply.get("idle")) is not bool:
            fail("MACOS_PROXY_HELPER_REPLY_INVALID")
        if not reply["idle"]:
            return "routing_active"
    return value


def install_helper(source: Path, *, local: bool = False) -> str:
    with lifecycle_operation():
        record_path = _record_path()
        verified = _verify_app(source)
        if not local:
            _require_notarized(source, verified)
        record = {
            "version": 1,
            "mode": "local" if local else "managed",
            **verified,
            "notarized": not local,
        }
        for item in source.rglob("*"):
            if item.is_symlink():
                fail("MACOS_PROXY_HELPER_APP_INVALID")
        if local:
            if os.path.lexists(record_path):
                previous = _installed()
                if previous != record:
                    fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
            if os.path.lexists(APP):
                fail("MACOS_PROXY_HELPER_ALREADY_INSTALLED")
            if os.path.lexists(LOCAL_APP) and _verify_app(LOCAL_APP) != verified:
                fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
            value = _command(
                source,
                MANAGER,
                "install-local",
                verified["identities"]["manager"],
                privileged=True,
            )
            if value.get("status") != "ready" or _verify_app(LOCAL_APP) != verified:
                fail("MACOS_PROXY_HELPER_INSTALLATION_INVALID")
            config_manager._atomic_write_json(record_path, record)
            return "ready"
        if os.path.lexists(LOCAL_APP):
            fail("MACOS_PROXY_HELPER_ALREADY_INSTALLED")
        if os.path.lexists(APP):
            if _verify_app(APP) != verified:
                fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
            if os.path.lexists(record_path):
                _installed()
            config_manager._atomic_write_json(record_path, record)
            return cast(str, _command(APP, MANAGER, "register")["status"])
        if os.path.lexists(record_path):
            fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
        # Copy before registration; retain the exact signed identity for subsequent
        # operations. Never overwrite another app or silently adopt an update.
        with tempfile.TemporaryDirectory(
            prefix=".lightnow-helper-", dir=APP.parent
        ) as stage:
            candidate = Path(stage) / APP.name
            shutil.copytree(source, candidate)
            if _verify_app(candidate) != verified:
                fail("MACOS_PROXY_HELPER_INSTALLATION_CHANGED")
            if os.path.lexists(APP):
                fail("MACOS_PROXY_HELPER_ALREADY_INSTALLED")
            candidate.rename(APP)
        config_manager._atomic_write_json(record_path, record)
        return cast(str, _command(APP, MANAGER, "register")["status"])


def require_helper() -> None:
    status = helper_status()
    if status not in {"ready", "routing_active"}:
        fail(
            "MACOS_PROXY_HELPER_APPROVAL_REQUIRED"
            if status == "requires_approval"
            else "MACOS_PROXY_HELPER_NOT_READY"
        )


def require_idle_routing() -> None:
    """Never reload a listener while a saved system route still depends on it."""
    if not os.path.lexists(config_manager.config_dir) or not _record_path().exists():
        return
    state = helper_status()
    if state == "routing_active":
        fail("MACOS_PROXY_NETWORK_RESTORE_REQUIRED")
    if state != "ready":
        fail("MACOS_PROXY_HELPER_NOT_READY")


def open_approval() -> None:
    record = _installed()
    if record["mode"] == "local":
        fail("MACOS_PROXY_HELPER_LOCAL_SETUP_USES_SUDO")
    _command(APP, MANAGER, "open-settings")


def remove_helper() -> None:
    with lifecycle_operation():
        record = _installed()
        # Native completion confirms the daemon has exited; preserve the local
        # installation record on an incomplete or unexpected acknowledgement.
        app = _app(record)
        value = (
            _command(app, MANAGER, "uninstall-local", privileged=True)
            if record["mode"] == "local"
            else _command(app, MANAGER, "unregister")
        )
        if value.get("status") != "not_registered":
            fail("MACOS_PROXY_HELPER_REPLY_INVALID")
        _record_path().unlink()
        # Retain the app for the ordinary OS removal path, without deleting a bundle
        # that another installer could have replaced while unregistering.


def start_network_proxy(
    profile: str, service: str, port: int, pac: bytes, start: Callable[[], None]
) -> None:
    if re.fullmatch(r"macos-proxy-[a-f0-9]{32}", profile) is None:
        fail("MACOS_PROXY_NETWORK_REQUIRES_SHARED_PROXY")
    require_helper()
    start()
    deadline = time.monotonic() + 20
    url = f"http://127.0.0.1:{port}/lightnow-browser.pac"
    with httpx.Client(trust_env=False, timeout=1, follow_redirects=False) as client:
        while True:
            try:
                result = client.get(url)
                if result.status_code == 200 and result.content == pac:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() >= deadline:
                fail("MACOS_PROXY_PAC_NOT_READY")
            time.sleep(0.2)
    record = _installed()
    _command(_app(record), CONTROLLER, "activate", profile, service, str(port))


def restore_network_proxy(profile: str) -> bool:
    if not os.path.lexists(config_manager.config_dir) or not _record_path().exists():
        return False
    require_helper()
    record = _installed()
    value = _command(_app(record), CONTROLLER, "restore", profile)
    restored = value.get("restored")
    if not isinstance(restored, bool):
        fail("MACOS_PROXY_HELPER_REPLY_INVALID")
    return restored
