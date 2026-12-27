"""Own macOS login items for the LightNow browser and device proxies."""

import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkstemp
from xml.parsers.expat import ExpatError

from filelock import FileLock

from .native_setup import NativeSetupError, fail, stamp

_EXIT_TIMEOUT_SECONDS = 30


def _installed_cli() -> Path:
    selected = sys.argv[0]
    if Path(selected).name != "lightnow":
        selected = shutil.which("lightnow") or ""
    if not selected:
        fail("FIREFOX_AGENT_REQUIRES_INSTALLED_CLI")
    entry = Path(selected).absolute()
    try:
        info = entry.stat()
    except OSError:
        fail("FIREFOX_AGENT_REQUIRES_INSTALLED_CLI")
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (0, os.getuid())
        or info.st_mode & 0o022
        or not os.access(entry, os.X_OK)
    ):
        fail("FIREFOX_AGENT_REQUIRES_INSTALLED_CLI")
    return entry


def _definition(
    label: str,
    profile: str,
    executable: str,
    port: str,
    expiry: str | None,
    *,
    claude_web: bool = False,
    chatgpt_web: bool = True,
) -> dict[str, object]:
    if not Path(executable).is_absolute() or Path(executable).name != "lightnow":
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    if not re.fullmatch(r"[0-9]{4,5}", port) or not 1024 <= int(port) <= 65535:
        fail("FIREFOX_AGENT_INVALID_PORT")
    arguments = [
        executable,
        "ai-gateway-browser",
        "--profile",
        profile,
        "--listen-port",
        port,
    ]
    device_scope = profile.startswith("macos-proxy-")
    if device_scope:
        if expiry is not None:
            fail("MACOS_PROXY_RENEWS_AUTOMATICALLY")
        if claude_web:
            arguments.append("--claude-web")
        if not chatgpt_web:
            if not claude_web:
                fail("MACOS_PROXY_REQUIRES_BROWSER_TARGET")
            arguments.append("--no-chatgpt-web")
    else:
        if expiry is None:
            fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
        stamp(expiry)
        arguments.extend(("--expires-at", expiry))
    definition = {
        "Label": label,
        "LimitLoadToSessionType": "Aqua",
        "RunAtLoad": True,
        "ExitTimeOut": _EXIT_TIMEOUT_SECONDS,
        "ProgramArguments": arguments,
    }
    if device_scope:
        definition["KeepAlive"] = {"SuccessfulExit": False}
    return definition


def _read_agent(path: Path, label: str, profile: str) -> dict[str, object] | None:
    if not os.path.lexists(path):
        return None
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_size > 8192
    ):
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    try:
        definition: object = plistlib.loads(path.read_bytes())
    except (ValueError, plistlib.InvalidFileException, ExpatError, OSError):
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    if not isinstance(definition, dict):
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    args = definition.get("ProgramArguments")
    device_scope = profile.startswith("macos-proxy-")
    arg_counts = (6, 7, 8) if device_scope else (8,)
    if (
        not isinstance(args, list)
        or len(args) not in arg_counts
        or not all(isinstance(item, str) for item in args)
        or definition
        != _definition(
            label,
            profile,
            args[0],
            args[5],
            None if device_scope else args[7],
            claude_web=device_scope and "--claude-web" in args[6:],
            chatgpt_web=not (device_scope and "--no-chatgpt-web" in args[6:]),
        )
    ):
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    return definition


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/launchctl", *args],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "LC_ALL": "C"},
        check=False,
    )


def _registered(service: str) -> bool:
    result = _launchctl("print", service)
    if result.returncode == 0:
        return True
    if "Could not find service " in result.stderr:
        return False
    fail("FIREFOX_AGENT_STATUS_UNAVAILABLE")


def _stop_agent(service: str) -> None:
    if _launchctl("bootout", service).returncode:
        fail("FIREFOX_AGENT_STOP_FAILED")
    deadline = time.monotonic() + _EXIT_TIMEOUT_SECONDS + 5
    while _registered(service):
        if time.monotonic() >= deadline:
            fail("FIREFOX_AGENT_STOP_TIMEOUT")
        time.sleep(0.1)


def _write_agent(path: Path, definition: dict[str, object], *, replace: bool) -> None:
    fd, staged = mkstemp(prefix=".lightnow-agent-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            plistlib.dump(definition, stream)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(staged, path)
        else:
            os.link(staged, path)
    finally:
        Path(staged).unlink(missing_ok=True)


def _user_domain() -> str:
    if sys.platform != "darwin" or os.getuid() == 0:
        fail("FIREFOX_AGENT_REQUIRES_MACOS_USER")
    return f"gui/{os.getuid()}"


def browser_agent_status(profile: str) -> str:
    """Inspect an owned login item without starting it or refreshing a login."""
    if not re.fullmatch(r"(firefox|macos-proxy)-[a-f0-9]{32}", profile):
        fail("FIREFOX_AGENT_REQUIRES_FIREFOX_PROFILE")
    label = f"ai.lightnow.gateway.{profile}"
    path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    current = _read_agent(path, label, profile)
    loaded = _registered(f"{_user_domain()}/{label}")
    if loaded and current is None:
        fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    # Registration is not proof that the listener or hosted gateway is healthy.
    return (
        "registered" if loaded else "installed, stopped" if current else "not installed"
    )


def change_firefox_agent(
    profile: str,
    *,
    port: int,
    expiry: str | None,
    install_device: bool = False,
    claude_web: bool = False,
    chatgpt_web: bool = True,
) -> Path:
    """Install or remove only the LaunchAgent bound to this LightNow identity."""
    if not re.fullmatch(r"(firefox|macos-proxy)-[a-f0-9]{32}", profile):
        fail("FIREFOX_AGENT_REQUIRES_FIREFOX_PROFILE")
    is_device = profile.startswith("macos-proxy-")
    if (
        (is_device and expiry is not None)
        or (install_device and not is_device)
        or (claude_web and not install_device)
        or (not chatgpt_web and (not install_device or not claude_web))
    ):
        fail("MACOS_PROXY_AGENT_ARGUMENTS_INVALID")
    installing = expiry is not None or install_device
    label = f"ai.lightnow.gateway.{profile}"
    domain = _user_domain()
    service = f"{domain}/{label}"
    home_library = Path.home() / "Library"
    directory = home_library / "LaunchAgents"
    path = directory / f"{label}.plist"
    if expiry is not None:
        if stamp(expiry) <= datetime.now(timezone.utc):
            fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    for folder in (home_library, directory):
        if folder == directory and not os.path.lexists(folder):
            if not installing:
                if _registered(service):
                    fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
                return path
            folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
        ):
            fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")

    lock_path = path.with_suffix(".lock")
    if os.path.lexists(lock_path):
        info = lock_path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
    with FileLock(str(lock_path), mode=0o600, timeout=5):
        current = _read_agent(path, label, profile)
        loaded = _registered(service)
        if loaded and current is None:
            fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
        if not installing:
            if loaded:
                _stop_agent(service)
            if _read_agent(path, label, profile) != current:
                fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
            path.unlink(missing_ok=True)
            return path

        wanted = _definition(
            label,
            profile,
            str(_installed_cli()),
            str(port),
            expiry,
            claude_web=claude_web,
            chatgpt_web=chatgpt_web,
        )
        if current is not None and current != wanted:
            args = current["ProgramArguments"]
            if not is_device or not isinstance(args, list) or args[5] != str(port):
                fail("FIREFOX_AGENT_ALREADY_CONFIGURED")
            if loaded:
                _stop_agent(service)
            try:
                if _read_agent(path, label, profile) != current:
                    fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
                _write_agent(path, wanted, replace=True)
                if _launchctl("bootstrap", domain, str(path)).returncode:
                    fail("FIREFOX_AGENT_START_FAILED")
            except (NativeSetupError, OSError, subprocess.SubprocessError):
                actual = _read_agent(path, label, profile)
                if actual == wanted:
                    if _registered(service):
                        _stop_agent(service)
                    _write_agent(path, current, replace=True)
                elif actual != current:
                    fail("FIREFOX_AGENT_OWNERSHIP_CONFLICT")
                if (
                    loaded
                    and not _registered(service)
                    and _launchctl("bootstrap", domain, str(path)).returncode
                ):
                    fail("FIREFOX_AGENT_RESTORE_FAILED")
                raise
            return path
        if loaded:
            return path
        if current is None:
            _write_agent(path, wanted, replace=False)
        if _launchctl("bootstrap", domain, str(path)).returncode:
            if (
                current is None
                and not _registered(service)
                and _read_agent(path, label, profile) == wanted
            ):
                path.unlink()
            fail("FIREFOX_AGENT_START_FAILED")
        return path
