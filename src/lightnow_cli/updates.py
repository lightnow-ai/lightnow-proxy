"""Managed LightNow CLI and Local Proxy update lifecycle."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import Any

import httpx
from filelock import FileLock, Timeout
from packaging.version import InvalidVersion, Version

from . import __version__
from .client_artifact import ENGINE, ENTRYPOINTS, PACKAGE, ClientArtifact

RELEASE_CATALOG_URL = (
    "https://raw.githubusercontent.com/lightnow-ai/homebrew-tap/main/releases.json"
)
UPDATE_STATE_PATH = Path.home() / ".lightnow" / "update-state.json"
UPDATE_PENDING_PATH = Path.home() / ".lightnow" / ".update-check-pending"
CHECK_INTERVAL = timedelta(hours=24)
PENDING_MAX_AGE = timedelta(minutes=10)
PACKAGES = {PACKAGE: {"executable": "lightnow"}}
VERSION_PATTERN = re.compile(r"(?<![0-9])([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])")
UPDATE_ENV = {
    "PATH",
    "HOME",
    "USERPROFILE",
    "SYSTEMROOT",
    "APPDATA",
    "LOCALAPPDATA",
    "TMP",
    "TEMP",
    "TMPDIR",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_BIN_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "UV_TOOL_DIR",
    "UV_TOOL_BIN_DIR",
    "UV_CACHE_DIR",
    "UV_OFFLINE",
}


@dataclass
class PackageState:
    installed_version: str | None
    install_method: str
    latest_version: str | None
    status: str
    executable: str | None
    result: str = "checked"
    error: str | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_install_method(package: str, executable: str | None) -> str:
    if package not in PACKAGES or executable is None:
        return "unknown"
    try:
        path = str(Path(executable).expanduser().resolve()).lower()
    except OSError:
        path = executable.lower()
    path = path.replace("\\", "/")
    if f"/cellar/{package}/" in path or f"/homebrew/{package}/" in path:
        return "homebrew"
    if f"/pipx/venvs/{package}/" in path:
        return "pipx"
    if f"/uv/tools/{package}/" in path:
        return "uv"
    try:
        if (Path(executable).resolve().parent.parent / "uv-receipt.toml").is_file():
            return "uv"
    except OSError:
        pass
    return "unknown"


def parse_executable_version(output: str) -> str | None:
    for line in output.splitlines():
        tokens = line.strip().rsplit(maxsplit=1)
        if tokens and VERSION_PATTERN.match(tokens[-1]):
            try:
                return str(Version(tokens[-1]))
            except InvalidVersion:
                continue
    return None


def executable_version(executable: str | None) -> str | None:
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return parse_executable_version(f"{result.stdout}\n{result.stderr}")


def installed_package_state(package: str, latest: str | None) -> PackageState:
    executable_name = PACKAGES[package]["executable"]
    executable = shutil.which(executable_name)
    installed = None
    try:
        if executable and Path(executable).samefile(
            runtime_entrypoint(executable_name)
        ):
            installed = __version__
    except OSError:
        pass
    method = detect_install_method(package, executable)
    return PackageState(
        installed_version=installed,
        install_method=method,
        latest_version=latest,
        status=compare_status(installed, latest),
        executable=executable,
    )


def compare_status(installed: str | None, latest: str | None) -> str:
    if installed is None or latest is None:
        return "unknown"
    try:
        current_version = Version(installed)
        latest_version = Version(latest)
    except InvalidVersion:
        return "unknown"
    if current_version < latest_version:
        return "outdated"
    if current_version > latest_version:
        return "ahead"
    return "current"


def fetch_release_catalog() -> dict[str, str]:
    response = httpx.get(RELEASE_CATALOG_URL, timeout=5.0, follow_redirects=True)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("unsupported release catalog schema")
    packages = payload.get("packages")
    if not isinstance(packages, dict) or PACKAGE not in packages:
        raise ValueError("release catalog does not contain the supported packages")
    result: dict[str, str] = {}
    for package in PACKAGES:
        entry = packages.get(package)
        version = entry.get("version") if isinstance(entry, dict) else None
        if not isinstance(version, str):
            raise ValueError(f"release catalog entry is invalid: {package}")
        try:
            Version(version)
        except InvalidVersion as error:
            raise ValueError(
                f"release catalog version is invalid: {package}"
            ) from error
        result[package] = version
    return result


def build_update_state(candidate: ClientArtifact | None = None) -> dict[str, Any]:
    latest = candidate.version if candidate else fetch_release_catalog()[PACKAGE]
    return {
        "schema_version": 1,
        "checked_at": _iso(_utc_now()),
        "packages": {
            package: asdict(installed_package_state(package, latest))
            for package in PACKAGES
        },
    }


def write_update_state(state: dict[str, Any], path: Path | None = None) -> None:
    path = path or UPDATE_STATE_PATH
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path == UPDATE_STATE_PATH:
        path.parent.chmod(0o700)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, text=True
    )
    temporary_path = Path(temporary)
    try:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(state, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        path.chmod(0o600)
    finally:
        if fd >= 0:
            os.close(fd)
        if temporary_path.exists():
            temporary_path.unlink()


def read_update_state(path: Path | None = None) -> dict[str, Any] | None:
    path = path or UPDATE_STATE_PATH
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return (
        payload
        if isinstance(payload, dict) and payload.get("schema_version") == 1
        else None
    )


def state_is_fresh(state: dict[str, Any] | None, now: datetime | None = None) -> bool:
    if state is None or not isinstance(state.get("checked_at"), str):
        return False
    try:
        checked_at = datetime.fromisoformat(state["checked_at"].replace("Z", "+00:00"))
    except ValueError:
        return False
    try:
        age = (now or _utc_now()) - checked_at
    except TypeError:
        return False
    return timedelta(0) <= age < CHECK_INTERVAL


def refresh_update_state(
    path: Path | None = None, candidate: ClientArtifact | None = None
) -> dict[str, Any]:
    state = build_update_state(candidate)
    write_update_state(state, path or UPDATE_STATE_PATH)
    return state


def runtime_entrypoint(name: str) -> Path:
    filename = f"{name}.exe" if os.name == "nt" else name
    return Path(sysconfig.get_path("scripts"), filename)


def _update_run(
    command: list[str], *, timeout: int
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            env={key: value for key, value in os.environ.items() if key in UPDATE_ENV},
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(
            "The runtime package manager could not complete the operation"
        ) from None


def _verify_uv_owner(command: str) -> Path:
    prefix = Path(sys.prefix).resolve()
    try:
        installed = metadata.distribution(PACKAGE)
        entries = {
            item.name: item.value
            for item in installed.entry_points
            if item.group == "console_scripts"
        }
    except metadata.PackageNotFoundError:
        raise ValueError(
            "The current CLI does not belong to an installed LightNow runtime"
        ) from None
    if any(metadata.distributions(name="lightnow-cli")):
        raise ValueError(
            "The runtime environment also contains the separate LightNow CLI distribution"
        )
    if (
        not Path(str(installed.locate_file(""))).resolve().is_relative_to(prefix)
        or entries != ENTRYPOINTS
    ):
        raise ValueError(
            "The current distribution does not own exactly the lightnow command"
        )
    if not (prefix / "uv-receipt.toml").is_file():
        raise ValueError(
            "Verified updates require one uv tool installation owning lightnow"
        )
    arguments = [command, "tool", "dir", "--no-config"]
    tools = Path(_update_run(arguments, timeout=10).stdout.strip())
    launchers = Path(_update_run([*arguments, "--bin"], timeout=10).stdout.strip())
    if (
        not tools.is_absolute()
        or not launchers.is_absolute()
        or not (tools / PACKAGE).is_dir()
        or (tools / PACKAGE).resolve() != prefix
    ):
        raise ValueError(
            "The selected uv tool directory does not own the running LightNow runtime"
        )
    for name in ENTRYPOINTS:
        invocation = shutil.which(name)
        launcher = launchers / runtime_entrypoint(name).name
        try:
            if (
                invocation
                and launcher.is_file()
                and Path(invocation).parent.resolve() == launchers.resolve()
                and launcher.samefile(runtime_entrypoint(name))
            ):
                continue
        except OSError:
            pass
        raise ValueError(
            "The lightnow command on PATH must belong to this uv tool installation"
        )
    return prefix


def _verify_installed_artifact(candidate: ClientArtifact, wheel: Path) -> None:
    # Read in a fresh interpreter. This process still has the old runtime loaded.
    probe = _update_run(
        [
            sys.executable,
            "-I",
            "-c",
            """
from importlib.metadata import distribution
import json
dist = distribution('lightnow-proxy')
print(json.dumps([dist.version, json.loads(dist.read_text('direct_url.json'))]))
""",
        ],
        timeout=10,
    )
    try:
        version, origin = json.loads(probe.stdout)
        url = origin["url"]
        digest = origin.get("archive_info", {}).get("hashes", {}).get("sha256")
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Installed runtime metadata could not be verified") from None
    if version != candidate.version or not (
        url == f"{wheel.as_uri()}#sha256={candidate.sha256}"
        or (url == wheel.as_uri() and digest == candidate.sha256)
    ):
        raise ValueError("Installed runtime did not come from the approved wheel")
    if candidate.engine_sha256:
        engine = Path(sysconfig.get_path("platlib")) / ENGINE
        if (
            engine.is_symlink()
            or not engine.is_file()
            or hashlib.sha256(engine.read_bytes()).hexdigest()
            != candidate.engine_sha256
        ):
            raise ValueError(
                "Installed inspection engine does not match the approved wheel"
            )
    for name in ENTRYPOINTS:
        if executable_version(str(runtime_entrypoint(name))) != candidate.version:
            raise ValueError(
                "The installed command did not report the approved runtime version"
            )


def apply_updates(
    state: dict[str, Any],
    candidate: ClientArtifact | None = None,
    path: Path | None = None,
) -> tuple[dict[str, Any], bool]:
    packages = state.get("packages")
    if not isinstance(packages, dict):
        return state, False
    install_attempted = False
    persist = False
    with ExitStack() as update:
        try:
            if candidate is None:
                raise ValueError(
                    "Supply a signed wheel with --signed-wheel and --trusted-key"
                )
            command = shutil.which("uv")
            if not command:
                raise ValueError("uv is required to update this runtime installation")
            owner = _verify_uv_owner(command)
            update.enter_context(
                FileLock(str(owner.parent / ".lightnow-runtime-update.lock"), timeout=0)
            )
            _verify_uv_owner(command)
            if not candidate.engine_sha256:
                raise ValueError("A native runtime update requires a signed wheel")
            if Version(candidate.version) < Version(metadata.version(PACKAGE)):
                raise ValueError(
                    "Runtime updates do not downgrade the installed distribution"
                )
            write_update_state(state, path)
            persist = True
            # uv records the exact wheel URL in the tool receipt. Keep it valid
            # after this process exits and replace the old URL constraint in one
            # install operation. "tool upgrade" would require both URLs at once.
            cache = owner.parent / ".lightnow-wheels" / candidate.sha256
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            wheel = cache / candidate.filename
            with tempfile.TemporaryDirectory(dir=cache) as stage:
                staged = Path(stage) / candidate.filename
                staged.write_bytes(candidate.data)
                staged.replace(wheel)
            install_attempted = True
            _update_run(
                [
                    command,
                    "tool",
                    "install",
                    f"{PACKAGE} @ {wheel.as_uri()}#sha256={candidate.sha256}",
                    "--python",
                    str(Path(sys.executable).resolve()),
                    "--no-config",
                    "--no-python-downloads",
                    "--keyring-provider",
                    "disabled",
                    "--reinstall-package",
                    PACKAGE,
                ],
                timeout=300,
            )
            _verify_installed_artifact(candidate, wheel)
            error = None
        except Timeout:
            error = "Another update is already running for this LightNow runtime"
        except (OSError, ValueError) as failure:
            error = (
                str(failure)
                if isinstance(failure, ValueError)
                else "Could not prepare the runtime update"
            )
        for package, info in PACKAGES.items():
            entry = packages.get(package)
            if not isinstance(entry, dict):
                continue
            if error is None and candidate is not None:
                entry.update(
                    installed_version=candidate.version,
                    install_method="uv",
                    latest_version=candidate.version,
                    executable=shutil.which(info["executable"]),
                    status="current",
                )
            elif install_attempted:
                entry.update(installed_version=None, status="unknown")
            entry.update(result="updated" if error is None else "failed", error=error)
        state["checked_at"] = _iso(_utc_now())
        if persist:
            write_update_state(state, path)
        return state, error is None


def should_check_automatically() -> bool:
    return bool(
        sys.stdout.isatty()
        and not os.environ.get("CI")
        and not os.environ.get("LIGHTNOW_NO_UPDATE_CHECK")
        and not os.environ.get("LIGHTNOW_UPDATE_HELPER")
    )


def cached_outdated_packages(state: dict[str, Any] | None) -> list[str]:
    packages = state.get("packages") if isinstance(state, dict) else None
    if not isinstance(packages, dict):
        return []
    return (
        [PACKAGE]
        if any(
            isinstance(entry, dict) and entry.get("status") == "outdated"
            for entry in packages.values()
        )
        else []
    )


def start_background_refresh() -> None:
    state = read_update_state()
    if state_is_fresh(state):
        return
    UPDATE_PENDING_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        pending_modified_at = UPDATE_PENDING_PATH.stat().st_mtime
    except FileNotFoundError:
        pass
    else:
        age = _utc_now() - datetime.fromtimestamp(pending_modified_at, UTC)
        if age < PENDING_MAX_AGE:
            return
        UPDATE_PENDING_PATH.unlink(missing_ok=True)
    try:
        descriptor = os.open(
            UPDATE_PENDING_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
        )
    except FileExistsError:
        return
    os.close(descriptor)
    environment = os.environ.copy()
    environment["LIGHTNOW_UPDATE_HELPER"] = "1"
    try:
        subprocess.Popen(
            [sys.executable, "-m", "lightnow_cli.main", "_refresh-update-state"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            start_new_session=True,
        )
    except OSError:
        UPDATE_PENDING_PATH.unlink(missing_ok=True)
