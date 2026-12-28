"""Read the existing qualified client artifact without contacting its producer."""

from __future__ import annotations

import configparser
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from email.parser import Parser
from pathlib import Path, PurePosixPath
from stat import S_ISLNK
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from packaging.tags import sys_tags
from packaging.utils import parse_wheel_filename
from packaging.version import Version

PACKAGE = "lightnow-proxy"
ENTRYPOINTS = {
    "lightnow": "lightnow_cli.main:cli",
    "lightnow-proxy": "lightnow_cli.main:cli",
}
PUBLIC_REPOSITORY = "lightnow-ai/lightnow-proxy"
SCHEMA = "platform.lightnow.ai/feature-stack-client-artifact/v1"
MANIFEST_LIMIT = 65536
ENGINE = (
    "lightnow_gateway/_inspection_native.pyd"
    if sys.platform == "win32"
    else "lightnow_gateway/_inspection_native.abi3.so"
)
WHEEL_LIMIT = 64 * 1024 * 1024


@dataclass(frozen=True)
class ClientArtifact:
    filename: str
    version: str
    sha256: str
    data: bytes
    engine_sha256: str | None = None


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Candidate files must be regular local files")
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise ValueError("Could not read the candidate files") from None
    if len(data) > limit:
        raise ValueError("Candidate file exceeds the supported size")
    return data


def _strict_object(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(values)
    if len(result) != len(values):
        raise ValueError("Candidate manifest contains duplicate fields")
    return result


def read_client_artifact(manifest_path: Path, manifest_sha256: str) -> ClientArtifact:
    manifest = _read(manifest_path, MANIFEST_LIMIT)
    if hashlib.sha256(manifest).hexdigest() != manifest_sha256:
        raise ValueError(
            "Candidate manifest SHA-256 does not match the approved artifact"
        )
    try:
        payload = json.loads(manifest, object_pairs_hook=_strict_object)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("Invalid candidate manifest JSON") from None
    if (
        not isinstance(payload, dict)
        or payload.get("schemaVersion") != SCHEMA
        or payload.get("component") != "proxy"
        or payload.get("packageName") != PACKAGE
        or payload.get("repository") != PUBLIC_REPOSITORY
    ):
        raise ValueError(
            "Candidate provenance does not identify a LightNow Proxy distribution"
        )
    source = payload.get("source")
    if (
        not isinstance(source, dict)
        or source.get("kind") != "pull-request"
        or source.get("workflowPath") != ".github/workflows/ci.yml"
        or any(
            type(source.get(key)) is not int or source[key] < 1
            for key in ("number", "runId", "runAttempt")
        )
        or any(
            not isinstance(value := source.get(key), str)
            or not re.fullmatch(r"[0-9a-f]{40}", value)
            for key in ("headRevision", "checkoutRevision")
        )
    ):
        raise ValueError("Candidate CI source provenance is incomplete")
    version = payload.get("packageVersion")
    if not isinstance(version, str) or str(Version(version)) != version:
        raise ValueError("Invalid candidate package version")
    prefix = f"lightnow_proxy-{version}"
    filename = f"{prefix}-py3-none-any.whl"
    if payload.get("filename") != filename:
        raise ValueError("Candidate must be the LightNow Proxy universal wheel")
    data = _read(manifest_path.parent / filename, WHEEL_LIMIT)
    digest = hashlib.sha256(data).hexdigest()
    if payload.get("sha256") != digest:
        raise ValueError("Candidate wheel SHA-256 does not match its manifest")
    _verify_wheel(data, f"{prefix}.dist-info/", version)
    return ClientArtifact(filename, version, digest, data)


def read_signed_wheel(path: Path, trusted_key: Path) -> ClientArtifact:
    """Verify a detached signature against an independently provisioned key."""
    data = _read(path, WHEEL_LIMIT)
    signature = _read(path.with_suffix(".whl.sig"), 64)
    key = load_pem_public_key(_read(trusted_key, 4096))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Expected an Ed25519 verification key")
    # sha256sum format. Bind the exact filename, including version and platform.
    checksum = hashlib.sha256(data).hexdigest()
    try:
        key.verify(signature, f"{checksum}  {path.name}\n".encode())
    except InvalidSignature:
        raise ValueError("Invalid runtime signature") from None
    package, version, build, tags = parse_wheel_filename(path.name)
    if package != PACKAGE or build or len(tags) != 1 or tags.isdisjoint(sys_tags()):
        raise ValueError("Incompatible runtime package or platform")
    tag = next(iter(tags))
    if (
        tag.interpreter != "cp311"
        or tag.abi != "abi3"
        or path.name != f"lightnow_proxy-{version}-{tag}.whl"
    ):
        raise ValueError("Unexpected native wheel tag or filename")
    _verify_wheel(data, f"lightnow_proxy-{version}.dist-info/", str(version), str(tag))
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        engines = [
            n
            for n in wheel.namelist()
            if PurePosixPath(n).name.startswith("_inspection_native")
        ]
        if engines != [ENGINE] or wheel.getinfo(ENGINE).file_size > WHEEL_LIMIT:
            raise ValueError("Expected exactly one native inspection engine")
        engine = wheel.read(ENGINE)
    _probe_engine(engine)
    return ClientArtifact(
        path.name,
        str(version),
        checksum,
        data,
        hashlib.sha256(engine).hexdigest(),
    )


def _probe_engine(engine: bytes) -> None:
    # Load only authenticated bytes in a fresh process before modifying a tool.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / Path(ENGINE).name
        path.write_bytes(engine)
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    """
import importlib.util
import sys
spec = importlib.util.spec_from_file_location("_inspection_native", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
version = module.self_test()
if type(version) is not int or version != 1:
    raise ValueError("Unsupported inspection ABI")
""",
                    str(path),
                ],
                timeout=15,
                check=True,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Cannot load the signed inspection engine") from None


class _EntryPoints(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        # Console script names are case-sensitive.
        return optionstr


def _verify_wheel(
    data: bytes, metadata_prefix: str, version: str, native_tag: str | None = None
) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as wheel:
            entries = wheel.infolist()
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)) or [
                name for name in names if name.endswith(".dist-info/METADATA")
            ] != [metadata_prefix + "METADATA"]:
                raise ValueError("Candidate must contain exactly one distribution")
            if any(
                PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts
                or ".data/scripts/" in name
                or "\\" in name
                or S_ISLNK(entry.external_attr >> 16)
                for name, entry in zip(names, entries)
            ):
                raise ValueError("Candidate contains unsafe wheel entries")
            if native_tag and any(
                n.endswith((".rs", ".dfa", ".pyc", "/Cargo.lock", "/Cargo.toml"))
                or ".data/" in n
                for n in names
            ):
                raise ValueError("Unexpected files in the native wheel")
            headers = []
            for name in ("METADATA", "WHEEL", "entry_points.txt"):
                entry = wheel.getinfo(metadata_prefix + name)
                if entry.file_size > MANIFEST_LIMIT:
                    raise ValueError(
                        "Candidate wheel metadata exceeds the supported size"
                    )
                headers.append(wheel.read(entry).decode("utf-8"))
    except (zipfile.BadZipFile, UnicodeError, KeyError):
        raise ValueError("Candidate is missing valid wheel metadata") from None
    metadata, format_headers = map(Parser().parsestr, headers[:2])
    if (
        metadata.get_all("Name") != [PACKAGE]
        or metadata.get_all("Version") != [version]
        or format_headers.get_all("Root-Is-Purelib")
        != ["false" if native_tag else "true"]
        or format_headers.get_all("Tag") != [native_tag or "py3-none-any"]
    ):
        raise ValueError("Candidate wheel name, version or wheel tag does not match")
    config = _EntryPoints(interpolation=None)
    try:
        config.read_string(headers[2])
    except configparser.Error:
        raise ValueError("Candidate wheel entrypoints are invalid") from None
    commands = (
        config["console_scripts"] if config.has_section("console_scripts") else {}
    )
    if (
        dict(commands) != ENTRYPOINTS
        or config.has_section("gui_scripts")
        or config.defaults()
    ):
        raise ValueError(
            "Candidate wheel must provide exactly lightnow and its lightnow-proxy alias"
        )
