"""Provision the pinned browser kernel in the owned LightNow cache."""

import asyncio
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from filelock import AsyncFileLock, Timeout

from lightnow_gateway import browser_kernel as artifact
from lightnow_proxy.private_files import check_windows

from .browser_setup import private_directory
from .native_setup import fail

_DOWNLOAD_DEADLINE = 120
_CHUNK_SIZE = 1024 * 1024
_ASSET_HOST = "release-assets.githubusercontent.com"


def _asset_redirect(response: httpx.Response) -> httpx.URL:
    target = httpx.URL(response.headers.get("location", ""))
    if (
        response.status_code not in {302, 307}
        or target.scheme != "https"
        or target.host != _ASSET_HOST
        or target.port not in {None, 443}
        or target.userinfo
        or target.fragment
        or not target.path.startswith("/github-production-release-asset/")
    ):
        fail("UNEXPECTED_BROWSER_KERNEL_REDIRECT")
    return target


async def _write_asset(response: httpx.Response, destination: Path) -> None:
    expected_size = artifact.BROWSER_KERNEL_SIZE
    if (
        response.status_code != 200
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        fail("BROWSER_KERNEL_DOWNLOAD_FAILED")
    declared = response.headers.get("content-length")
    if declared is not None and declared != str(expected_size):
        fail("BROWSER_KERNEL_SIZE_MISMATCH")
    size = 0
    with os.fdopen(
        os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as binary:
        async for chunk in response.aiter_raw(chunk_size=_CHUNK_SIZE):
            size += len(chunk)
            if size > expected_size:
                fail("BROWSER_KERNEL_SIZE_MISMATCH")
            binary.write(chunk)
        if size != expected_size:
            fail("BROWSER_KERNEL_SIZE_MISMATCH")
        binary.flush()
        os.fsync(binary.fileno())


async def _download_asset(destination: Path) -> None:
    try:
        async with asyncio.timeout(_DOWNLOAD_DEADLINE):
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=20,
                headers={"accept-encoding": "identity"},
            ) as client:
                async with client.stream("GET", artifact.BROWSER_KERNEL_URL) as first:
                    if first.status_code == 200:
                        await _write_asset(first, destination)
                        return
                    if not first.is_redirect:
                        fail("BROWSER_KERNEL_DOWNLOAD_FAILED")
                    target = _asset_redirect(first)
                async with client.stream("GET", target) as asset_response:
                    await _write_asset(asset_response, destination)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL):
        fail("BROWSER_KERNEL_DOWNLOAD_FAILED")


def _owned_entry(path: Path) -> None:
    info = path.lstat()
    check_windows(path)
    if os.name != "nt" and (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
    ):
        fail("UNSAFE_BROWSER_KERNEL_CACHE")


async def resolve_browser_kernel(config_dir: Path, override: Path | None) -> Path:
    if override is not None:
        return artifact.verify_browser_kernel(override)
    artifact.require_browser_kernel_platform()
    private_directory(config_dir)
    cache = config_dir / "browser-kernels"
    version = cache / f"v{artifact.BROWSER_KERNEL_VERSION}"
    private_directory(cache, create=True)
    private_directory(version, create=True)
    lock_path = version / "download.lock"
    if os.path.lexists(lock_path):
        _owned_entry(lock_path)
    try:
        async with AsyncFileLock(
            str(lock_path), mode=0o600, timeout=_DOWNLOAD_DEADLINE
        ):
            target = version / artifact.BROWSER_KERNEL_ASSET
            if os.path.lexists(target):
                _owned_entry(target)
                return artifact.verify_browser_kernel(target)
            with TemporaryDirectory(prefix=".download-", dir=version) as temporary:
                staged = Path(temporary) / artifact.BROWSER_KERNEL_ASSET
                await _download_asset(staged)
                artifact.verify_browser_kernel(staged, executable=False)
                if os.name != "nt":
                    staged.chmod(0o700)
                try:
                    os.link(staged, target)
                except FileExistsError:
                    fail("BROWSER_KERNEL_CACHE_CONFLICT")
            _owned_entry(target)
            return artifact.verify_browser_kernel(target)
    except Timeout:
        fail("BROWSER_KERNEL_CACHE_BUSY")
