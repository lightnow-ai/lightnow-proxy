"""Verify an offline release set without installing or importing native code."""

import argparse
import hashlib
import json
import subprocess
import tomllib
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from lightnow_cli.client_artifact import WHEEL_LIMIT, _verify_wheel

PLATFORMS = ("macosx_14_0_arm64", "manylinux_2_34_x86_64", "win_amd64")
LOADER = "lightnow_gateway/inspection_engine.py"


def verify_contents(path: Path, version: str, tag: str, sources: dict[str, bytes]):
    """Match the checkout, including the native loader's platform-specific pin."""
    info = f"lightnow_proxy-{version}.dist-info/"
    _verify_wheel(path.read_bytes(), info, version, tag)
    suffix = "pyd" if tag.endswith("win_amd64") else "abi3.so"
    engine = f"lightnow_gateway/_inspection_native.{suffix}"
    routes = "lightnow_gateway/browser_routes.json"
    files = set(sources) | {engine, routes}
    files.update(info + name for name in ("WHEEL", "METADATA", "entry_points.txt", "RECORD"))
    files.update(
        info + "licenses/" + name
        for name in (
            "LICENSE",
            "ApiTree-EULA.txt",
            "presidio-analyzer-2.2.366.MIT",
            "gitleaks.MIT",
            "cargo.txt",
        )
    )
    with zipfile.ZipFile(path) as wheel:
        # auditwheel may include directory entries on Linux.
        if {i.filename for i in wheel.infolist() if not i.is_dir()} != files:
            raise ValueError(f"Unexpected wheel contents: {path.name}")
        if not wheel.getinfo(engine).file_size or not wheel.getinfo(routes).file_size:
            raise ValueError("Missing native code or browser routes")
        digest = hashlib.sha256(wheel.read(engine)).hexdigest().encode()
        for name, source in sources.items():
            if name == LOADER:
                source = source.replace(b"@ENGINE_SHA256@", digest)
            if wheel.read(name) != source:
                raise ValueError(f"Wheel source differs from checkout: {name}")


def verify(directory: Path, signer: Ed25519PublicKey, version: str, tree: bytes, sources: dict[str, bytes]):
    tags = {f"lightnow_proxy-{version}-cp311-abi3-{p}.whl": f"cp311-abi3-{p}" for p in PLATFORMS}
    expected = {"CLIENT_TREE", "SHA256SUMS", "SHA256SUMS.sig"} | set(tags) | {name + ".sig" for name in tags}
    if {p.name for p in directory.iterdir()} != expected or any(
        p.is_symlink() or not p.is_file() or not 0 < p.stat().st_size <= WHEEL_LIMIT for p in directory.iterdir()
    ):
        raise ValueError("Expected three signed platform wheels, client tree and signed checksums")
    if (directory / "CLIENT_TREE").read_bytes() != tree:
        raise ValueError("Release set belongs to a different source tree")
    lines = []
    for name in sorted(tags) + ["CLIENT_TREE"]:
        digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        line = f"{digest}  {name}\n".encode()
        if name in tags:
            signer.verify((directory / (name + ".sig")).read_bytes(), line)
        lines.append(line)
    manifest = b"".join(lines)
    if (directory / "SHA256SUMS").read_bytes() != manifest:
        raise ValueError("Release checksums differ from the supplied files")
    signer.verify((directory / "SHA256SUMS.sig").read_bytes(), manifest)
    for name, tag in tags.items():
        verify_contents(directory / name, version, tag, sources)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    key = load_pem_public_key(args.public_key.read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Expected an independently provisioned Ed25519 release key")
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    version = project["version"]
    server = json.loads(Path("server.json").read_text())
    if (
        args.tag != f"v{version}"
        or project["name"] != "lightnow-proxy"
        or project["scripts"] != {"lightnow": "lightnow_cli.main:cli"}
        or server["version"] != version
        or server["name"] != "io.github.lightnow-ai/lightnow-proxy"
        or [(p["identifier"], p["version"]) for p in server["packages"]] != [("lightnow-proxy", version)]
    ):
        raise ValueError("Release tag, package and MCP registry must agree")
    tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"])
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "src"]).decode().split("\0")
    sources = {p[4:]: Path(p).read_bytes() for p in paths if p.endswith((".py", ".proto"))}
    verify(args.directory, key, version, tree, sources)


if __name__ == "__main__":
    main()
