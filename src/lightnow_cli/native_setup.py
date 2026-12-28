"""One-time native configuration using existing session/device/API authorities."""

from __future__ import annotations

import json
import os
import re
import socket
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID, uuid5

from filelock import FileLock

from lightnow_gateway.native_client import (
    CLAUDE_ALTERNATE_PROVIDER_FLAGS,
    CODEX_COMPACT_CONFIG,
    CODEX_PREFIX,
    CODEX_RETRY_LIMITS,
    FILTERED_CODEX_PREFIX,
    gateway_origin,
)
from lightnow_gateway.transport_contract import LIGHTNOW_AI_CREDENTIAL, TARGET_ID
from lightnow_proxy.private_files import check_windows
from lightnow_proxy.registry import RegistryApiClient

from .config import ConfigManager


class NativeSetupError(ValueError):
    """Fixed safe failure code; never include response/config/token contents."""


class SetupClient(StrEnum):
    CLAUDE = "claude-code"
    CODEX = "codex"
    CHROME = "chrome"
    FIREFOX = "firefox"
    MACOS_PROXY = "macos-proxy"
    WINDOWS_PROXY = "windows-proxy"

    @property
    def is_device_proxy(self) -> bool:
        return self in {SetupClient.MACOS_PROXY, SetupClient.WINDOWS_PROXY}

    @property
    def is_browser(self) -> bool:
        return self in {
            SetupClient.CHROME,
            SetupClient.FIREFOX,
            SetupClient.MACOS_PROXY,
            SetupClient.WINDOWS_PROXY,
        }


def codex_provider(client_id: Any) -> str:
    return "lightnow_native_" + UUID(uid(client_id)).hex


def codex_profile(
    endpoint: str, header: str, client_id: str, *, legacy: bool = False
) -> bytes:
    from .commands.integrations import toml_string

    retries = "" if legacy else "\n".join(CODEX_RETRY_LIMITS) + "\n"
    summary = (
        CODEX_COMPACT_CONFIG + "\n" if endpoint.endswith(FILTERED_CODEX_PREFIX) else ""
    )
    return (
        f"{summary}model_provider = {toml_string(codex_provider(client_id))}\n\n"
        f"[model_providers.{codex_provider(client_id)}]\n"
        'name = "LightNow Gateway"\n'
        f"base_url = {toml_string(endpoint)}\n"
        'wire_api = "responses"\n'
        "requires_openai_auth = true\nsupports_websockets = false\n"
        f"{retries}"
        'http_headers = { "X-LightNow-Authorization" = ' + toml_string(header) + " }\n"
    ).encode()


def issued_codex_profiles(
    endpoint: str, header: str, client_id: str
) -> tuple[bytes, ...]:
    # Only the previous direct endpoint had a variant without retry limits.
    previous = endpoint.removesuffix(FILTERED_CODEX_PREFIX) + CODEX_PREFIX
    current = codex_profile(endpoint, header, client_id)
    return (
        current,
        current.removeprefix((CODEX_COMPACT_CONFIG + "\n").encode()),
        codex_profile(previous, header, client_id),
        codex_profile(previous, header, client_id, legacy=True),
    )


def codex_preflight(
    config: dict[str, Any],
    endpoint: str,
    owned: bool,
    before: bytes | None,
    client_id: str | None,
) -> list[tuple[str, str]]:
    if before is not None and not owned:
        fail("UNOWNED_CODEX_PROFILE")
    if before is None:
        if owned:
            fail("NATIVE_CONFIG_INCOMPLETE")
        return []
    provider_id = codex_provider(client_id)
    provider = config.get("model_providers", {})
    provider = provider.get(provider_id, {}) if isinstance(provider, dict) else {}
    headers = provider.get("http_headers", {}) if isinstance(provider, dict) else {}
    header = (
        headers.get("X-LightNow-Authorization") if isinstance(headers, dict) else None
    )
    # Exact bytes distinguish TOML false from 0 and preserve user edits.
    if not isinstance(header, str) or before not in issued_codex_profiles(
        endpoint, header, uid(client_id)
    ):
        fail("NATIVE_CODEX_PROFILE_CONFLICT")
    if not header.startswith("Bearer ") or not LIGHTNOW_AI_CREDENTIAL.fullmatch(
        header[7:]
    ):
        fail("NATIVE_CREDENTIAL_MISMATCH")
    return [("X-LightNow-Authorization", header)]


def fail(code: str) -> NoReturn:
    raise NativeSetupError(code)


def stamp(value: Any) -> datetime:
    if not isinstance(value, str):
        fail("INVALID_CREDENTIAL_DATES")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail("INVALID_CREDENTIAL_DATES")
    if result.tzinfo is None:
        fail("INVALID_CREDENTIAL_DATES")
    return result


def credential_expiry(expires_at: str) -> str:
    # Registry returns whole seconds. Never round up or relax the binding check.
    expiry = stamp(expires_at).replace(microsecond=0)
    if expiry <= datetime.now(timezone.utc):
        fail("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    return expiry.isoformat()


def uid(value: Any) -> str:
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        fail("INVALID_DEVICE_IDENTITY")


def metadata(
    payload: dict[str, Any], device: str, client: str, scope_id: str | None, user: str
) -> dict[str, Any]:
    data = payload.get("data")
    if not isinstance(data, dict) or set(data) != {
        "runtime_client_id",
        "runtime_device_id",
        "user_id",
        "scope_type",
        "scope_id",
        "credential",
    }:
        fail("INVALID_CREDENTIAL_METADATA")
    if (
        uid(data["runtime_device_id"]) != device
        or uid(data["runtime_client_id"]) != client
        or uid(data["user_id"]) != user
        or data["scope_type"] != "tenant"
        or (scope_id is not None and uid(data["scope_id"]) != scope_id)
    ):
        fail("CREDENTIAL_SCOPE_MISMATCH")
    uid(data["scope_id"])
    credential = data["credential"]
    if credential is not None:
        if not isinstance(credential, dict) or set(credential) != {
            "id",
            "gateway_id",
            "issued_at",
            "expires_at",
            "revoked_at",
        }:
            fail("INVALID_CREDENTIAL_METADATA")
        uid(credential["id"])
        if (
            not isinstance(credential["gateway_id"], str)
            or not 1 <= len(credential["gateway_id"]) <= 80
        ):
            fail("INVALID_GATEWAY_BINDING")
        if stamp(credential["expires_at"]) <= stamp(credential["issued_at"]):
            fail("INVALID_CREDENTIAL_DATES")
        if credential["revoked_at"] is not None:
            stamp(credential["revoked_at"])
    return data


def private_object(
    path: Path, *, codex: bool = False
) -> tuple[dict[str, Any], bytes | None]:
    check_windows(path.parent, directory=True)
    check_windows(path)
    if path.is_symlink() or path.parent.is_symlink():
        fail("UNSAFE_NATIVE_CONFIG_PATH")
    if path.exists():
        if (
            not path.is_file()
            or os.name != "nt"
            and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022)
        ):
            fail("UNSAFE_NATIVE_CONFIG_PATH")
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024:
            fail("NATIVE_CONFIG_TOO_LARGE")
        try:
            value = tomllib.loads(raw.decode()) if codex else json.loads(raw)
        except (ValueError, UnicodeError):
            fail("INVALID_NATIVE_CONFIG")
        if not isinstance(value, dict):
            fail("INVALID_NATIVE_CONFIG")
        return value, raw
    return {}, None


def header_lines(value: Any) -> list[tuple[str, str]]:
    if value is None:
        return []
    if not isinstance(value, str):
        fail("INVALID_NATIVE_HEADERS")
    result = []
    for line in value.splitlines():
        name, separator, content = line.partition(":")
        if (
            not separator
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or any(ord(char) < 32 or ord(char) > 126 for char in content)
        ):
            fail("INVALID_NATIVE_HEADERS")
        result.append((name, content.strip()))
    if len({name.lower() for name, _ in result}) != len(result):
        fail("DUPLICATE_NATIVE_HEADERS")
    return result


def preflight(
    config: dict[str, Any], endpoint: str, owned: bool
) -> list[tuple[str, str]]:
    env = config.get("env", {})
    if not isinstance(env, dict) or "apiKeyHelper" in config:
        fail("NATIVE_PROVIDER_AUTH_CONFLICT")
    forbidden = {"ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"}
    if forbidden & env.keys() or any(os.environ.get(key) for key in forbidden):
        fail("NATIVE_PROVIDER_AUTH_CONFLICT")
    for source in (env, os.environ):
        if any(
            str(source.get(name, "")).lower() in {"true", "1", "on", "yes"}
            for name in CLAUDE_ALTERNATE_PROVIDER_FLAGS
        ):
            fail("NATIVE_PROVIDER_CONFLICT")
    if env.get("ANTHROPIC_BASE_URL", endpoint) != endpoint:
        fail("NATIVE_GATEWAY_CONFLICT")
    if os.environ.get("ANTHROPIC_BASE_URL", endpoint) != endpoint or os.environ.get(
        "ANTHROPIC_CUSTOM_HEADERS"
    ):
        fail("NATIVE_GATEWAY_ENV_CONFLICT")
    headers = header_lines(env.get("ANTHROPIC_CUSTOM_HEADERS"))
    if any(
        name.lower() in {"authorization", "x-api-key", "host"} for name, _ in headers
    ):
        fail("NATIVE_PROVIDER_AUTH_CONFLICT")
    if not owned and any(name.lower().startswith("x-lightnow-") for name, _ in headers):
        fail("UNOWNED_LIGHTNOW_CONFIG")
    if owned and headers and env.get("ANTHROPIC_BASE_URL") != endpoint:
        fail("NATIVE_CONFIG_INCOMPLETE")
    return headers


async def verify_setup_session(
    registry: RegistryApiClient,
    session_id: str,
    expected_user: str,
    tenant_id: str,
    gateway_id: str,
) -> None:
    config = registry.config
    if (
        not config.use_cli_session
        or not config.cli_session_path
        or not config.expected_subject
        or not config.expected_issuer
        or config.cli_tenant_id != uid(tenant_id)
        or not 1 <= len(gateway_id) <= 80
    ):
        fail("NAMED_SCOPE_REQUIRED")
    session = await registry._cli_session()
    if (
        session.session_id != session_id
        or session.tenant_id is not None
        or session.raw.get("registry_api_url") != str(config.base_url).rstrip("/")
    ):
        fail("NAMED_SCOPE_MISMATCH")
    claims = session.token_claims()
    if claims.get("preferred_username") != expected_user:
        fail("EXPECTED_USER_MISMATCH")


def issued_setup_credential(
    issued: dict[str, Any],
    device_id: str,
    client_id: str,
    scope_id: str,
    user_id: str,
    gateway_id: str,
    expires_at: str,
) -> tuple[str, str]:
    if not isinstance(issued.get("data"), dict):
        fail("INVALID_ISSUED_CREDENTIAL")
    secret = issued["data"]
    payload = {
        "data": {
            key: value
            for key, value in secret.items()
            if key not in {"token", "token_type"}
        }
    }
    result = metadata(payload, device_id, client_id, scope_id, user_id)
    token = secret.get("token")
    active = result["credential"]
    if (
        set(secret) != set(payload["data"]) | {"token", "token_type"}
        or not isinstance(token, str)
        or not LIGHTNOW_AI_CREDENTIAL.fullmatch(token)
        or secret.get("token_type") != "Bearer"
        or active is None
        or token[6:38] != UUID(active["id"]).hex
        or active["gateway_id"] != gateway_id
        or active["revoked_at"] is not None
        or stamp(active["expires_at"]) <= datetime.now(timezone.utc)
        or stamp(active["expires_at"]) != stamp(expires_at)
    ):
        fail("ISSUED_CREDENTIAL_BINDING_MISMATCH")
    return token, active["id"]


async def register_setup_client(
    registry: RegistryApiClient,
    installation_id: str,
    client_instance: str,
    client: SetupClient,
    device_name: str | None,
    *,
    expected_client: str | None = None,
) -> tuple[str, str, str, str]:
    from .commands.integrations import runtime_device_platform

    registration = await registry.register_native_device_client(
        installation_id,
        client_instance,
        hostname=socket.gethostname(),
        platform=runtime_device_platform(),
        name=str(client),
    )
    device = registration.get("device")
    if not isinstance(device, dict) or device.get("installation_id") != installation_id:
        fail("REGISTRATION_BINDING_MISMATCH")
    matches = [
        item
        for item in device.get("clients", [])
        if isinstance(item, dict)
        and item.get("client_instance_id") == client_instance
        and item.get("name") == client
    ]
    if len(matches) != 1 or not isinstance(device.get("user"), dict):
        fail("REGISTRATION_BINDING_MISMATCH")
    device_id, client_id, user_id = (
        uid(device.get("id")),
        uid(matches[0].get("id")),
        uid(device["user"].get("id")),
    )
    if expected_client is not None and client_id != expected_client:
        fail("REGISTRATION_BINDING_MISMATCH")
    if device_name is not None:
        if (
            not device_name.strip()
            or len(device_name) > 120
            or any(ord(c) < 32 for c in device_name)
        ):
            fail("INVALID_DEVICE_NAME")
        updated = await registry.native_device_name(device_id, device_name)
        device = updated.get("device", updated)
        if not isinstance(device, dict) or uid(device.get("id")) != device_id:
            fail("REGISTRATION_BINDING_MISMATCH")
    name = device.get("display_name") or device.get("name")
    if not isinstance(name, str) or not name:
        fail("DEVICE_LABEL_UNAVAILABLE")
    return device_id, client_id, user_id, name


@dataclass(frozen=True)
class NativeSetup:
    registry: RegistryApiClient
    installation_id: str
    session_id: str
    expected_user: str
    tenant_id: str
    gateway: str
    gateway_id: str
    target_id: str | None
    settings: Path
    manager: ConfigManager
    project_dir: Path | None = None
    client: SetupClient = SetupClient.CLAUDE

    @property
    def endpoint(self) -> str:
        origin = str(gateway_origin(self.gateway)).rstrip("/")
        if self.client == SetupClient.CODEX:
            if self.target_id is not None:
                fail("NATIVE_CODEX_TARGET_UNSUPPORTED")
            return origin + FILTERED_CODEX_PREFIX
        if not isinstance(self.target_id, str) or not TARGET_ID.fullmatch(
            self.target_id
        ):
            fail("INVALID_GATEWAY_TARGET")
        return origin + "/targets/" + self.target_id

    @property
    def receipt_path(self) -> Path:
        # Ownership receipt only, not a second secret/permission/profile store.
        return self.settings.with_name(self.settings.name + ".lightnow-ai.json")

    def binding(self) -> dict[str, str | None]:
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
            "target_id": self.target_id,
        }

    async def verify_session(self) -> None:
        if os.name not in {"posix", "nt"}:
            fail("NATIVE_CONFIG_OS_UNSUPPORTED")
        if self.client not in {SetupClient.CLAUDE, SetupClient.CODEX}:
            fail("NATIVE_CLIENT_UNSUPPORTED")
        if self.client == SetupClient.CODEX and not re.fullmatch(
            r"[A-Za-z0-9_-]+\.config\.toml", self.settings.name
        ):
            fail("EXPLICIT_CODEX_PROFILE_REQUIRED")
        await verify_setup_session(
            self.registry,
            self.session_id,
            self.expected_user,
            self.tenant_id,
            self.gateway_id,
        )

    async def configure(
        self, expires_at: str, *, device_name: str | None = None, replace: bool = False
    ) -> str:
        await self.verify_session()
        expires_at = credential_expiry(expires_at)
        endpoint = self.endpoint
        if self.client == SetupClient.CLAUDE and self.project_dir is not None:
            for filename in ("settings.json", "settings.local.json"):
                project_settings = self.project_dir / ".claude" / filename
                if project_settings != self.settings and project_settings.exists():
                    project_config, _ = private_object(project_settings)
                    preflight(project_config, endpoint, False)
        if self.settings.is_symlink() or self.settings.parent.is_symlink():
            fail("UNSAFE_NATIVE_CONFIG_PATH")
        self.settings.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_windows(self.settings.parent, directory=True)
        if os.name != "nt" and (
            self.settings.parent.stat().st_uid != os.getuid()
            or self.settings.parent.stat().st_mode & 0o022
        ):
            fail("UNSAFE_NATIVE_CONFIG_PATH")
        lock_path = self.settings.with_name(self.settings.name + ".lightnow.lock")
        if (
            lock_path.is_symlink()
            or lock_path.exists()
            and os.name != "nt"
            and lock_path.stat().st_uid != os.getuid()
        ):
            fail("UNSAFE_NATIVE_CONFIG_PATH")
        check_windows(lock_path)
        with FileLock(str(lock_path), timeout=10):
            config, before = private_object(
                self.settings, codex=self.client == SetupClient.CODEX
            )
            receipt, before_receipt = private_object(self.receipt_path)
            owned = receipt.get("binding") == self.binding()
            if receipt and not owned:
                fail("NATIVE_SCOPE_OR_TARGET_CONFLICT")
            if (
                self.client == SetupClient.CODEX
                and owned
                and before is not None
                and os.name != "nt"
                and self.settings.stat().st_mode & 0o077
            ):
                fail("UNSAFE_NATIVE_CONFIG_PATH")
            headers = (
                codex_preflight(
                    config,
                    endpoint,
                    owned,
                    before,
                    receipt.get("runtime_client_id"),
                )
                if self.client == SetupClient.CODEX
                else preflight(config, endpoint, owned)
            )
            client_instance = str(
                uuid5(UUID(self.installation_id), f"ai-gateway:{self.client}:default")
            )
            device_id, client_id, user_id, name = await register_setup_client(
                self.registry,
                self.installation_id,
                client_instance,
                self.client,
                device_name,
                expected_client=(
                    uid(receipt.get("runtime_client_id"))
                    if self.client == SetupClient.CODEX and owned
                    else None
                ),
            )
            value, etag = await self.registry.ai_client_credential(
                "GET", device_id, client_id
            )
            # X-Tenant selects the external identifier. Only this authorized GET
            # maps the registered resource to the canonical internal scope ID.
            data = metadata(value, device_id, client_id, None, user_id)
            scope_id = uid(data["scope_id"])
            if owned and receipt.get("scope_id") != scope_id:
                fail("CREDENTIAL_SCOPE_MISMATCH")
            current = data["credential"]
            native_header = next(
                (
                    value
                    for key, value in headers
                    if key.lower() == "x-lightnow-authorization"
                ),
                None,
            )
            if current is not None and current["gateway_id"] != self.gateway_id:
                fail("CREDENTIAL_GATEWAY_MISMATCH")
            if (
                owned
                and current is not None
                and receipt.get("credential_id") == current["id"]
                and current["revoked_at"] is None
                and stamp(current["expires_at"]) > datetime.now(timezone.utc)
                and native_header is not None
                and not replace
            ):
                token = native_header.removeprefix("Bearer ")
                if (
                    not LIGHTNOW_AI_CREDENTIAL.fullmatch(token)
                    or token[6:38] != UUID(current["id"]).hex
                ):
                    fail("NATIVE_CREDENTIAL_MISMATCH")
                if self.client == SetupClient.CODEX and before != codex_profile(
                    endpoint, native_header, client_id
                ):
                    # Upgrade only an unchanged, owned profile after validating
                    # the credential. Neither rotate the key nor rewrite the receipt.
                    if (
                        private_object(self.settings, codex=True)[1] != before
                        or private_object(self.receipt_path)[1] != before_receipt
                    ):
                        fail("NATIVE_CONFIG_CHANGED")
                    self.manager._atomic_write_bytes(
                        self.settings, codex_profile(endpoint, native_header, client_id)
                    )
                return name
            if current is not None and not replace:
                fail("EXPLICIT_CREDENTIAL_REPLACEMENT_REQUIRED")
            issued, issued_etag = await self.registry.ai_client_credential(
                "PUT", device_id, client_id, etag=etag, expires_at=expires_at
            )
            planned: dict[Path, bytes] = {}
            try:
                token, credential_id = issued_setup_credential(
                    issued,
                    device_id,
                    client_id,
                    scope_id,
                    user_id,
                    self.gateway_id,
                    expires_at,
                )
                if (
                    private_object(
                        self.settings, codex=self.client == SetupClient.CODEX
                    )[1]
                    != before
                    or private_object(self.receipt_path)[1] != before_receipt
                ):
                    fail("NATIVE_CONFIG_CHANGED")
                if self.client == SetupClient.CODEX:
                    settings_bytes = codex_profile(
                        endpoint, "Bearer " + token, client_id
                    )
                else:
                    env = dict(config.get("env", {}))
                    kept = [
                        key + ": " + value
                        for key, value in headers
                        if key.lower() != "x-lightnow-authorization"
                    ]
                    env.update(
                        ANTHROPIC_BASE_URL=endpoint,
                        ANTHROPIC_CUSTOM_HEADERS="\n".join(
                            [*kept, "X-LightNow-Authorization: Bearer " + token]
                        ),
                    )
                    updated = {**config, "env": env}
                    settings_bytes = (json.dumps(updated, indent=2) + "\n").encode()
                marker = {
                    "version": 1,
                    "binding": self.binding(),
                    "device_id": device_id,
                    "runtime_client_id": client_id,
                    "user_id": user_id,
                    "scope_id": scope_id,
                    "credential_id": credential_id,
                }
                planned = {
                    self.settings: settings_bytes,
                    self.receipt_path: (json.dumps(marker, indent=2) + "\n").encode(),
                }
                self.manager._atomic_write_bytes(self.settings, planned[self.settings])
                self.manager._atomic_write_bytes(
                    self.receipt_path, planned[self.receipt_path]
                )
            except BaseException:
                revoke_failed = False
                try:
                    await self.registry.ai_client_credential(
                        "DELETE", device_id, client_id, etag=issued_etag
                    )
                except Exception:
                    revoke_failed = True
                # Restore only bytes written by this transaction. Never replace
                # a concurrent editor's changes with the old snapshot.
                try:
                    for path, previous in (
                        (self.settings, before),
                        (self.receipt_path, before_receipt),
                    ):
                        if (
                            path in planned
                            and private_object(
                                path,
                                codex=self.client == SetupClient.CODEX
                                and path == self.settings,
                            )[1]
                            == planned[path]
                        ):
                            if previous is None:
                                path.unlink(missing_ok=True)
                            else:
                                self.manager._atomic_write_bytes(path, previous)
                except Exception:
                    raise NativeSetupError(
                        "SETUP_FAILED_LOCAL_RESTORE_REQUIRED"
                    ) from None
                if revoke_failed:
                    raise NativeSetupError("SETUP_FAILED_REVOKE_REQUIRED") from None
                raise
            return name

    async def revoke(self) -> None:
        await self.verify_session()
        check_windows(self.settings.parent, directory=True)
        check_windows(Path(str(self.settings) + ".lightnow.lock"))
        with FileLock(str(self.settings) + ".lightnow.lock", timeout=10):
            config, before = private_object(
                self.settings, codex=self.client == SetupClient.CODEX
            )
            receipt, before_receipt = private_object(self.receipt_path)
            if receipt.get("binding") != self.binding():
                fail("NATIVE_SCOPE_OR_TARGET_CONFLICT")
            device, client, user = (
                uid(receipt.get(key))
                for key in ("device_id", "runtime_client_id", "user_id")
            )
            value, etag = await self.registry.ai_client_credential(
                "GET", device, client
            )
            current = metadata(
                value, device, client, uid(receipt.get("scope_id")), user
            )["credential"]
            if current is not None and current["id"] != receipt.get("credential_id"):
                fail("CREDENTIAL_REPLACED_ELSEWHERE")
            await self.registry.ai_client_credential(
                "DELETE", device, client, etag=etag
            )
            if self.client == SetupClient.CODEX:
                providers = config.get("model_providers", {})
                provider = (
                    providers.get(codex_provider(client), {})
                    if isinstance(providers, dict)
                    else {}
                )
                headers = (
                    provider.get("http_headers", {})
                    if isinstance(provider, dict)
                    else {}
                )
                header = (
                    headers.get("X-LightNow-Authorization")
                    if isinstance(headers, dict)
                    else None
                )
                prefix = "Bearer ln_ai_" + UUID(receipt["credential_id"]).hex + "_"
                if (
                    isinstance(header, str)
                    and header.startswith(prefix)
                    and before in issued_codex_profiles(self.endpoint, header, client)
                    and private_object(self.settings, codex=True)[1] == before
                ):
                    self.settings.unlink()
                if private_object(self.receipt_path)[1] == before_receipt:
                    self.receipt_path.unlink()
                return
            env = dict(config.get("env", {}))
            lines = header_lines(env.get("ANTHROPIC_CUSTOM_HEADERS"))
            prefix = "Bearer ln_ai_" + UUID(receipt["credential_id"]).hex + "_"
            if not any(
                key.lower() == "x-lightnow-authorization" and value.startswith(prefix)
                for key, value in lines
            ):
                self.receipt_path.unlink()
                return
            if env.get("ANTHROPIC_BASE_URL") == self.endpoint:
                env.pop("ANTHROPIC_BASE_URL", None)
            headers = [
                key + ": " + value
                for key, value in lines
                if not (
                    key.lower() == "x-lightnow-authorization"
                    and value.startswith(prefix)
                )
            ]
            if headers:
                env["ANTHROPIC_CUSTOM_HEADERS"] = "\n".join(headers)
            else:
                env.pop("ANTHROPIC_CUSTOM_HEADERS", None)
            self.manager._atomic_write_json(self.settings, {**config, "env": env})
            self.receipt_path.unlink()
