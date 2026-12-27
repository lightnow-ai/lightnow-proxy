"""Identity of the reviewed native browser transport kernel."""

import hashlib
import os
import platform
from pathlib import Path

BROWSER_KERNEL_VERSION = "1.8.1"
BROWSER_KERNEL_DIGESTS = {
    "agentgateway-darwin-arm64": "90351959e1d9ebf8f78eec915ea15100ef1d90eac2cbae5bb764e55aba5ce945",
    "agentgateway-windows-amd64.exe": "67d99d62fd7faadab39ad70c03e2a50983d4fc8c02470309912fed16441f7b8b",
}
if os.name == "nt":
    BROWSER_KERNEL_ASSET = "agentgateway-windows-amd64.exe"
    BROWSER_KERNEL_SIZE = 112_195_584
else:
    BROWSER_KERNEL_ASSET = "agentgateway-darwin-arm64"
    BROWSER_KERNEL_SIZE = 94_462_656
BROWSER_KERNEL_SHA256 = BROWSER_KERNEL_DIGESTS[BROWSER_KERNEL_ASSET]
BROWSER_KERNEL_URL = (
    "https://github.com/agentgateway/agentgateway/releases/download/"
    f"v{BROWSER_KERNEL_VERSION}/{BROWSER_KERNEL_ASSET}"
)


def require_browser_kernel_platform() -> None:
    expected = ("Windows", "amd64") if os.name == "nt" else ("Darwin", "arm64")
    if (platform.system(), platform.machine().lower()) != expected:
        raise ValueError("Browser transport kernel is unsupported on this platform")


def verify_browser_kernel(path: Path, *, executable: bool = True) -> Path:
    """Verify the installed binary or an inert download before making it executable."""
    require_browser_kernel_platform()
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or (executable and not os.access(path, os.X_OK))
    ):
        raise ValueError("The verified browser transport kernel is required")
    with path.open("rb") as binary:
        if (
            os.fstat(binary.fileno()).st_size != BROWSER_KERNEL_SIZE
            or hashlib.file_digest(binary, "sha256").hexdigest()
            != BROWSER_KERNEL_SHA256
        ):
            raise ValueError(
                "The browser transport kernel does not match the reviewed release"
            )
    return path
