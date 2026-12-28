"""Prepare private trust material for Gateway-owned browser profiles."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import ssl
import stat
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from lightnow_gateway.transport_contract import CLAUDE_WEB_HOST
from lightnow_proxy.private_files import check_windows

from .native_setup import NativeSetupError, fail
from .tls import browser_profile_tls_context

CHATGPT_HOST = "chatgpt.com"
SERVER_CA_NAME = "LightNow Gateway server issuer"
CLIENT_CA_NAME = "LightNow Gateway profile client issuer"
CLIENT_NAME = "LightNow Gateway profile client"
NSS_DATABASES = ("cert9.db", "key4.db")
NSS_LOCATIONS = (Path("/opt/homebrew/opt/nss/bin"), Path("/usr/local/opt/nss/bin"))


@dataclass(frozen=True)
class ServerTrust:
    directory: Path

    @property
    def server_certificate(self) -> Path:
        return self.directory / "server-cert.pem"

    @property
    def server_key(self) -> Path:
        return self.directory / "server-key.pem"

    @property
    def server_ca(self) -> Path:
        return self.directory / "server-ca.pem"

    @property
    def server_certificate_fingerprint(self) -> str:
        certificate = x509.load_pem_x509_certificate(
            _private_file(self.server_certificate)
        )
        return certificate.fingerprint(hashes.SHA256()).hex()

    @property
    def server_ca_fingerprint(self) -> str:
        certificate = x509.load_pem_x509_certificate(_private_file(self.server_ca))
        return certificate.fingerprint(hashes.SHA256()).hex()


@dataclass(frozen=True)
class FirefoxTrust(ServerTrust):
    @property
    def profile_client_ca(self) -> Path:
        return self.directory / "client-ca.pem"

    @property
    def client_certificate(self) -> Path:
        return self.directory / "client-cert.pem"

    @property
    def client_enrollment(self) -> Path:
        return self.directory / "firefox-client.p12"


def firefox_nss_tools() -> Path:
    for directory in NSS_LOCATIONS:
        if all(
            (directory / tool).is_file() and os.access(directory / tool, os.X_OK)
            for tool in ("certutil", "pk12util")
        ):
            return directory
    fail("FIREFOX_NSS_TOOLS_REQUIRED")


def _nss(tool: Path, database: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            [str(tool), "-d", f"sql:{database}", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        fail("FIREFOX_PROFILE_TRUST_UNAVAILABLE")
    return result.stdout


def _name(name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])


def _certificate(
    subject: x509.Name,
    issuer: x509.Name,
    key: ec.EllipticCurvePrivateKey,
    now: datetime,
) -> x509.CertificateBuilder:
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=90))
    )


def _authority(
    name: str,
    now: datetime,
    *,
    server: bool,
    additional_names: tuple[x509.GeneralName, ...] = (),
    server_name: str = CHATGPT_HOST,
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    identity = _name(name)
    builder = (
        _certificate(identity, identity, key, now)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
    )
    if server:
        builder = builder.add_extension(
            x509.NameConstraints([x509.DNSName(server_name), *additional_names], None),
            critical=True,
        )
    return key, builder.sign(key, hashes.SHA256())


def _private_write(path: Path, content: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as handle:
        check_windows(path)
        handle.write(content)


def _private_file(path: Path, *, browser: str = "FIREFOX") -> bytes:
    info = path.lstat()
    check_windows(path)
    if os.name != "nt" and (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        fail(f"UNSAFE_{browser}_TRUST_PATH")
    if info.st_size > 16_384:
        fail(f"{browser}_PROFILE_TRUST_UNAVAILABLE")
    return path.read_bytes()


def device_trust(slot: Path, browser_host: str) -> ServerTrust:
    if browser_host == CHATGPT_HOST:
        return ServerTrust(slot / "transport")
    if browser_host == CLAUDE_WEB_HOST:
        return ServerTrust(slot / "claude-web-transport")
    fail("UNSUPPORTED_MACOS_PROXY_DESTINATION")


def prepare_device_trust(
    slot: Path, *, browser_host: str = CHATGPT_HOST
) -> ServerTrust:
    """Issue a device-local HTTPS server identity for the inspected destination."""
    trust = device_trust(slot, browser_host)
    trust.directory.mkdir(mode=0o700)
    check_windows(trust.directory, directory=True)
    now = datetime.now(timezone.utc)
    issuer = (
        (
            "LightNow Windows Gateway issuer"
            if os.name == "nt"
            else "LightNow macOS Gateway issuer"
        )
        if browser_host == CHATGPT_HOST
        else "LightNow Claude Web issuer"
    )
    issuer_key, ca = _authority(issuer, now, server=True, server_name=browser_host)
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        _certificate(_name(browser_host), ca.subject, key, now)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(browser_host)]), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
    )
    _private_write(trust.server_ca, ca.public_bytes(serialization.Encoding.PEM))
    _private_write(
        trust.server_certificate, certificate.public_bytes(serialization.Encoding.PEM)
    )
    _private_write(
        trust.server_key,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    return trust


def _write_identity(
    trust: FirefoxTrust, *, password: bytes | None = None
) -> tuple[bytes, bytes]:
    now = datetime.now(timezone.utc)
    server_issuer_key, server_ca = _authority(SERVER_CA_NAME, now, server=True)
    client_issuer_key, client_ca = _authority(CLIENT_CA_NAME, now, server=False)
    server_key = ec.generate_private_key(ec.SECP256R1())
    client_key = ec.generate_private_key(ec.SECP256R1())
    server_cert = (
        _certificate(_name(CHATGPT_HOST), server_ca.subject, server_key, now)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(CHATGPT_HOST)]), critical=False
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(server_issuer_key, hashes.SHA256())
    )
    client_cert = (
        _certificate(_name(CLIENT_NAME), client_ca.subject, client_key, now)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .sign(client_issuer_key, hashes.SHA256())
    )
    for path, certificate in (
        (trust.server_certificate, server_cert),
        (trust.server_ca, server_ca),
        (trust.profile_client_ca, client_ca),
        (trust.client_certificate, client_cert),
    ):
        _private_write(path, certificate.public_bytes(serialization.Encoding.PEM))
    _private_write(
        trust.server_key,
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    enrollment_chain = None
    if password is None:
        password = secrets.token_urlsafe(32).encode()
    else:
        enrollment_chain = [client_ca]
    identity = pkcs12.serialize_key_and_certificates(
        CLIENT_NAME.encode(),
        client_key,
        client_cert,
        enrollment_chain,
        serialization.BestAvailableEncryption(password),
    )
    return identity, password


def prepare_existing_firefox_trust(profile_dir: Path, password: bytes) -> FirefoxTrust:
    """Generate an import bundle without opening an existing Firefox store."""
    trust = FirefoxTrust(profile_dir / "transport")
    if os.path.lexists(trust.directory):
        info = trust.directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            fail("UNSAFE_FIREFOX_TRUST_PATH")
        try:
            key, certificate, chain = pkcs12.load_key_and_certificates(
                _private_file(trust.client_enrollment), password
            )
        except (OSError, ValueError):
            fail("FIREFOX_ENROLLMENT_BUNDLE_UNAVAILABLE")
        if (
            key is None
            or certificate is None
            or certificate.public_bytes(serialization.Encoding.PEM)
            != _private_file(trust.client_certificate)
            or len(chain) != 1
            or chain[0].public_bytes(serialization.Encoding.PEM)
            != _private_file(trust.profile_client_ca)
        ):
            fail("FIREFOX_ENROLLMENT_BUNDLE_MISMATCH")
        return trust

    with TemporaryDirectory(prefix=".trust-", dir=profile_dir) as temporary:
        staged = FirefoxTrust(Path(temporary) / "transport")
        staged.directory.mkdir(mode=0o700)
        identity, _ = _write_identity(staged, password=password)
        _private_write(staged.client_enrollment, identity)
        if os.path.lexists(trust.directory):
            fail("UNSAFE_FIREFOX_TRUST_PATH")
        staged.directory.rename(trust.directory)
    return trust


def _verify_nss(certutil: Path, profile: Path, trust: FirefoxTrust) -> None:
    _private_file(trust.server_key)
    server = x509.load_pem_x509_certificate(_private_file(trust.server_certificate))
    if server.not_valid_after_utc <= datetime.now(timezone.utc):
        fail("FIREFOX_PROFILE_TRUST_EXPIRED")
    matched = {}
    for line in _nss(certutil, profile, "-L").decode().splitlines():
        parts = line.rsplit(maxsplit=1)
        if len(parts) == 2:
            matched[parts[0].strip()] = parts[1]
    for nickname, path, trust_flags in (
        (SERVER_CA_NAME, trust.server_ca, "C,,"),
        (CLIENT_CA_NAME, trust.profile_client_ca, ",,"),
        (CLIENT_NAME, trust.client_certificate, "u,u,u"),
    ):
        cert = _nss(certutil, profile, "-L", "-n", nickname, "-r")
        expected = x509.load_pem_x509_certificate(_private_file(path)).public_bytes(
            serialization.Encoding.DER
        )
        if cert != expected or matched.get(nickname) != trust_flags:
            fail("FIREFOX_PROFILE_TRUST_MISMATCH")


def install_firefox_trust(
    profile_dir: Path, user_data_dir: Path, tools: Path
) -> FirefoxTrust:
    """Prepare private certificates under an owned profile while its browser is closed."""
    # BrowserSetup or the launcher holds both the ownership and Gecko locks.
    trust = FirefoxTrust(profile_dir / "transport")
    certutil, pk12util = (tools / "certutil", tools / "pk12util")
    pending = trust.directory / "pending-nss"
    if trust.directory.is_symlink() or pending.is_symlink():
        fail("UNSAFE_FIREFOX_TRUST_PATH")
    if not trust.directory.exists():
        if any(
            os.path.lexists(user_data_dir / name)
            for name in (*NSS_DATABASES, "pkcs11.txt")
        ):
            fail("UNOWNED_FIREFOX_TRUST_STORE")
        with TemporaryDirectory(prefix=".trust-", dir=profile_dir) as temporary:
            scratch = Path(temporary)
            staged = FirefoxTrust(scratch / "transport")
            staged.directory.mkdir(mode=0o700)
            database = staged.directory / pending.name
            database.mkdir(mode=0o700)
            identity, password = _write_identity(staged)
            _private_write(scratch / "client.p12", identity)
            _private_write(scratch / "password", password + b"\n")
            _nss(certutil, database, "-N", "--empty-password")
            _nss(
                certutil,
                database,
                "-A",
                "-n",
                SERVER_CA_NAME,
                "-t",
                "C,,",
                "-a",
                "-i",
                str(staged.server_ca),
            )
            _nss(
                certutil,
                database,
                "-A",
                "-n",
                CLIENT_CA_NAME,
                "-t",
                ",,",
                "-a",
                "-i",
                str(staged.profile_client_ca),
            )
            _nss(
                pk12util,
                database,
                "-i",
                str(scratch / "client.p12"),
                "-w",
                str(scratch / "password"),
            )
            _verify_nss(certutil, database, staged)
            (database / "pkcs11.txt").unlink(missing_ok=True)
            for name in NSS_DATABASES:
                (database / name).chmod(0o600)
            staged.directory.rename(trust.directory)
    for name in NSS_DATABASES:
        source, destination = pending / name, user_data_dir / name
        if destination.is_symlink():
            fail("UNSAFE_FIREFOX_TRUST_PATH")
        if source.exists():
            if destination.exists():
                if not source.samefile(destination):
                    fail("UNOWNED_FIREFOX_TRUST_STORE")
            else:
                os.link(source, destination)
    # Verify a private snapshot with NSS's built-in module only. A browser can
    # later add a pkcs11.txt to its profile, and the CLI must not load it.
    with TemporaryDirectory(prefix=".verify-nss-", dir=profile_dir) as temporary:
        snapshot = Path(temporary)
        for name in NSS_DATABASES:
            database = user_data_dir / name
            info = database.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                fail("UNSAFE_FIREFOX_TRUST_PATH")
            copied = snapshot / name
            shutil.copyfile(database, copied)
            copied.chmod(0o600)
        _verify_nss(certutil, snapshot, trust)
    if pending.exists():
        for name in NSS_DATABASES:
            (pending / name).unlink(missing_ok=True)
        pending.rmdir()
    return trust


_CHROME_CERTIFICATES = (
    "server-ca.cer",
    "outer.pem",
    "server.pem",
    "client-ca.pem",
    "client.pem",
)
_CHROME_TRUST_FILES = (*_CHROME_CERTIFICATES, "outer.key", "server.key", "client.key")


@dataclass(frozen=True)
class ChromeTrust:
    directory: Path

    @property
    def public_ca(self) -> Path:
        return self.directory / "server-ca.cer"

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            _private_file(self.public_ca, browser="CHROME")
        ).hexdigest()

    def contexts(self) -> tuple[ssl.SSLContext, ssl.SSLContext, ssl.SSLContext]:
        outer = browser_profile_tls_context(server=True)
        inner = browser_profile_tls_context(server=True)
        kernel = browser_profile_tls_context(server=False)
        kernel.load_verify_locations(
            cadata=ssl.DER_cert_to_PEM_cert(self.public_ca.read_bytes())
        )
        for context, name in ((outer, "outer"), (inner, "server"), (kernel, "client")):
            context.set_alpn_protocols(["http/1.1"])
            context.load_cert_chain(
                self.directory / f"{name}.pem", self.directory / f"{name}.key"
            )
        return outer, inner, kernel


def _write_chrome_trust(directory: Path) -> None:
    now = datetime.now(timezone.utc)
    loopback = ipaddress.IPv4Address("127.0.0.1")
    server_signer, server_ca = _authority(
        "LightNow Chrome profile server issuer",
        now,
        server=True,
        additional_names=(x509.IPAddress(ipaddress.IPv4Network("127.0.0.1/32")),),
    )
    client_signer, client_ca = _authority(
        "LightNow Chrome relay client issuer", now, server=False
    )
    _private_write(
        directory / "server-ca.cer", server_ca.public_bytes(serialization.Encoding.DER)
    )
    _private_write(
        directory / "client-ca.pem", client_ca.public_bytes(serialization.Encoding.PEM)
    )

    for label, identity, ca, signer, san in (
        ("outer", str(loopback), server_ca, server_signer, x509.IPAddress(loopback)),
        ("server", CHATGPT_HOST, server_ca, server_signer, x509.DNSName(CHATGPT_HOST)),
        ("client", "LightNow Chrome relay", client_ca, client_signer, None),
    ):
        key = ec.generate_private_key(ec.SECP256R1())
        certificate = (
            _certificate(
                x509.Name([]) if label == "outer" else _name(identity),
                ca.subject,
                key,
                now,
            )
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                critical=False,
            )
            .add_extension(
                x509.KeyUsage(
                    True, False, False, False, False, False, False, False, False
                ),
                critical=True,
            )
        )
        if san is not None:
            certificate = certificate.add_extension(
                x509.SubjectAlternativeName([san]), critical=label == "outer"
            )
        certificate = certificate.add_extension(
            x509.ExtendedKeyUsage(
                [
                    (
                        ExtendedKeyUsageOID.SERVER_AUTH
                        if san is not None
                        else ExtendedKeyUsageOID.CLIENT_AUTH
                    )
                ]
            ),
            critical=False,
        )
        _private_write(
            directory / f"{label}.pem",
            certificate.sign(signer, hashes.SHA256()).public_bytes(
                serialization.Encoding.PEM
            ),
        )
        _private_write(
            directory / f"{label}.key",
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        )

    receipt = {
        name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
        for name in _CHROME_TRUST_FILES
    }
    _private_write(
        directory / "receipt.json", json.dumps(receipt, sort_keys=True).encode()
    )


def chrome_trust(profile: Path, *, prepare: bool = False) -> ChromeTrust:
    """Keep the CLI-owned identity beside the profile. Chrome imports the public CA."""
    directory = profile / "transport"
    if prepare and not os.path.lexists(directory):
        with TemporaryDirectory(prefix=".trust-", dir=profile) as temporary:
            staging = Path(temporary) / "transport"
            staging.mkdir(mode=0o700)
            _write_chrome_trust(staging)
            if os.path.lexists(directory):
                fail("CHROME_PROFILE_TRUST_MISMATCH")
            staging.rename(directory)
    try:
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            fail("UNSAFE_CHROME_TRUST_PATH")
        receipt = json.loads(
            _private_file(directory / "receipt.json", browser="CHROME")
        )
        data = {
            name: _private_file(directory / name, browser="CHROME")
            for name in _CHROME_TRUST_FILES
        }
        if receipt != {
            name: hashlib.sha256(content).hexdigest() for name, content in data.items()
        }:
            fail("CHROME_PROFILE_TRUST_MISMATCH")
        certificates = [
            x509.load_der_x509_certificate(data["server-ca.cer"]),
            *(
                x509.load_pem_x509_certificate(data[name])
                for name in _CHROME_CERTIFICATES[1:]
            ),
        ]
    except NativeSetupError:
        raise
    except (OSError, ValueError):
        fail("CHROME_PROFILE_TRUST_REQUIRED")
    now = datetime.now(timezone.utc)
    if any(
        not (certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc)
        for certificate in certificates
    ):
        fail("CHROME_PROFILE_TRUST_EXPIRED")
    return ChromeTrust(directory)
