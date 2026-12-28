"""Offline release checks using throwaway keys and non-executable wheel fixtures."""

import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from check_release import LOADER, PLATFORMS, verify


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.key = Ed25519PrivateKey.generate()
        self.tree = b"a" * 40 + b"\n"
        self.sources = {"client.py": b"pass", LOADER: b"@ENGINE_SHA256@"}
        (self.directory / "CLIENT_TREE").write_bytes(self.tree)
        self.wheels = [self.wheel(platform) for platform in PLATFORMS]
        self.sign()

    def wheel(self, platform, *, metadata_tag=None, command="lightnow", extra=None):
        tag = f"cp311-abi3-{platform}"
        wheel = self.directory / f"lightnow_proxy-2.0.0-{tag}.whl"
        info = "lightnow_proxy-2.0.0.dist-info/"
        suffix = "pyd" if platform == "win_amd64" else "abi3.so"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("client.py", b"pass")
            archive.writestr(LOADER, hashlib.sha256(b"stub").hexdigest())
            archive.writestr(f"lightnow_gateway/_inspection_native.{suffix}", b"stub")
            archive.writestr("lightnow_gateway/browser_routes.json", "{}")
            archive.writestr(info + "RECORD", "")
            archive.writestr(info + "WHEEL", f"Root-Is-Purelib: false\nTag: {metadata_tag or tag}\n")
            archive.writestr(info + "METADATA", "Name: lightnow-proxy\nVersion: 2.0.0\n")
            archive.writestr(info + "entry_points.txt", (
                f"[console_scripts]\n{command} = lightnow_cli.main:cli\n"
                "lightnow-proxy = lightnow_cli.main:cli\n"
            ))
            for name in ("LICENSE", "ApiTree-EULA.txt", "presidio-analyzer-2.2.366.MIT", "gitleaks.MIT", "cargo.txt"):
                archive.writestr(info + "licenses/" + name, "notice")
            if extra:
                archive.writestr(extra, b"extra")
        return wheel

    def sign(self):
        manifest = b""
        for path in sorted(self.wheels) + [self.directory / "CLIENT_TREE"]:
            line = f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n".encode()
            manifest += line
            if path.suffix == ".whl":
                path.with_suffix(".whl.sig").write_bytes(self.key.sign(line))
        (self.directory / "SHA256SUMS").write_bytes(manifest)
        (self.directory / "SHA256SUMS.sig").write_bytes(self.key.sign(manifest))

    def verify(self):
        verify(self.directory, self.key.public_key(), "2.0.0", self.tree, self.sources)

    def test_exact_native_set(self):
        self.verify()

    def test_rejects_untrusted_key(self):
        self.key = Ed25519PrivateKey.generate()
        with self.assertRaises(InvalidSignature):
            self.verify()

    def test_rejects_unbound_tree(self):
        self.tree = b"b" * 40 + b"\n"
        with self.assertRaisesRegex(ValueError, "source tree"):
            self.verify()

    def test_rejects_modified_source_even_when_signed(self):
        self.sources["client.py"] = b"new"
        with self.assertRaisesRegex(ValueError, "source differs"):
            self.verify()

    def test_rejects_unauthenticated_manifest(self):
        (self.directory / "SHA256SUMS.sig").write_bytes(bytes(64))
        with self.assertRaises(InvalidSignature):
            self.verify()

    def test_rejects_tampering(self):
        self.wheels[0].write_bytes(b"modified")
        with self.assertRaises(InvalidSignature):
            self.verify()

    def test_rejects_extra_missing_and_symlinked_artifacts(self):
        wheel = self.wheels[0]
        extra = self.directory / "source.tar.gz"
        extra.write_bytes(b"archive")
        with self.assertRaises(ValueError):
            self.verify()
        extra.unlink()
        wheel.unlink()
        with self.assertRaises(ValueError):
            self.verify()
        wheel.symlink_to(self.wheels[1])
        with self.assertRaises(ValueError):
            self.verify()

    def test_signed_metadata_still_must_match(self):
        for change in (dict(metadata_tag="py3-none-any"), dict(command="other"), dict(extra="other.py")):
            with self.subTest(change=change):
                self.wheel(PLATFORMS[1], **change)
                self.sign()
                with self.assertRaises(ValueError):
                    self.verify()
