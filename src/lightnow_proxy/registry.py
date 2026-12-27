from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import logging
import os
from lightnow_proxy.private_files import check_windows, protect_open_file
from pathlib import Path
import tempfile
from time import monotonic, time
from typing import AsyncIterator, Awaitable, Callable, Literal
from uuid import UUID
from typing import Any
from urllib.parse import quote

import httpx
import jwt
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.oauth2.rfc7523 import PrivateKeyJWT
from filelock import FileLock, Timeout as FileLockTimeout
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from lightnow_proxy.auth import Principal
from lightnow_proxy.config import RegistryApiConfig, RuntimeUpstreamConfig, UpstreamConfig
from lightnow_proxy.discovery_contributions import sanitized_setup_preview
from lightnow_proxy.runtime_secrets import RuntimeSecretResolver
from lightnow_proxy.upstream import ToolInventory
from lightnow_proxy.mcp_content import (
    MCP_CONTENT_CAPABILITY, McpContentContext, McpInspectionUnavailable, initialize_inspection,
    parse_content_inspection,
)

logger = logging.getLogger(__name__)


class RegistryApiError(Exception):
    pass


class ManagedToolDenied(RegistryApiError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__("MANAGED_TOOL_DENIED")


MANAGED_DENIAL_REASONS = {
    "TOOL_NOT_SELECTED", "TOOL_SELECTION_REQUIRED", "TOOL_INVENTORY_UNAVAILABLE", "TOOL_INVENTORY_STALE",
    "TOOL_UNAVAILABLE", "TOOL_DEFINITION_CHANGED", "CONNECTION_ACCESS_DENIED", "PROFILE_ACCESS_DENIED",
    "PROFILE_UNAVAILABLE", "PROFILE_ROLE_DENIED", "PROFILE_AUDIENCE_DENIED", "ASSIGNMENT_UNAVAILABLE", "MANAGED_AUTHORITY_EXPIRED",
}


async def _release_file_lock(lock: FileLock) -> None:
    release_task = asyncio.create_task(asyncio.to_thread(lock.release))
    cancelled = False
    while not release_task.done():
        try:
            await asyncio.shield(release_task)
        except asyncio.CancelledError:
            cancelled = True

    release_task.result()
    if cancelled:
        raise asyncio.CancelledError


async def _acquire_file_lock(lock: FileLock) -> None:
    acquire_task = asyncio.create_task(asyncio.to_thread(lock.acquire))
    try:
        await asyncio.shield(acquire_task)
    except asyncio.CancelledError:
        loop = asyncio.get_running_loop()

        def release_if_acquired(completed: asyncio.Task[Any]) -> None:
            try:
                completed.result()
            except BaseException:
                return
            loop.create_task(_release_file_lock(lock))

        acquire_task.add_done_callback(release_if_acquired)
        raise


def _cli_session_file_lock(path: Path, timeout_seconds: float) -> FileLock:
    # Acquisition and release run in separate executor calls. FileLock's default
    # thread-local context cannot release an OS lock from a different worker.
    return FileLock(f"{path}.lock", timeout=timeout_seconds, thread_local=False)


@dataclass(frozen=True)
class CliSession:
    access_token: str
    refresh_token: str | None
    issuer: str
    client_id: str
    tenant_id: str | None
    session_id: str | None
    subject: str | None
    account_label: str | None
    raw: dict[str, Any]

    @classmethod
    def load(cls, path: Path) -> "CliSession":
        try:
            check_windows(path.parent, directory=True)
            check_windows(path)
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RegistryApiError("LightNow CLI session not found. Run `lightnow login` first.") from exc
        except json.JSONDecodeError as exc:
            raise RegistryApiError(f"LightNow CLI config is invalid JSON: {path}") from exc

        if not isinstance(raw, dict):
            raise RegistryApiError("LightNow CLI config must be a JSON object")
        access_token = raw.get("access_token")
        issuer = raw.get("issuer") or "https://auth.lightnow.ai/realms/lightnow"
        client_id = raw.get("client_id") or "lightnow-cli"
        refresh_token = raw.get("refresh_token")
        context_type = raw.get("context_type")
        context_tenant = raw.get("context_tenant")
        session_id = raw.get("session_id")
        subject = raw.get("subject")
        account_label = raw.get("account_label")
        if not isinstance(access_token, str) or access_token == "":
            raise RegistryApiError("LightNow CLI session has no access token. Run `lightnow login` first.")
        if not isinstance(issuer, str) or issuer == "":
            raise RegistryApiError("LightNow CLI config has no issuer")
        if not isinstance(client_id, str) or client_id == "":
            raise RegistryApiError("LightNow CLI config has no client_id")
        tenant_id = context_tenant if context_type == "tenant" and isinstance(context_tenant, str) else None
        return cls(
            access_token=access_token,
            refresh_token=refresh_token if isinstance(refresh_token, str) and refresh_token else None,
            issuer=issuer,
            client_id=client_id,
            tenant_id=tenant_id,
            session_id=session_id if isinstance(session_id, str) and session_id else None,
            subject=subject if isinstance(subject, str) and subject else None,
            account_label=account_label if isinstance(account_label, str) and account_label else None,
            raw=raw,
        )

    def token_claims(self) -> dict[str, Any]:
        """Decode binding claims used only for local consistency checks."""
        try:
            claims = jwt.decode(self.access_token, options={"verify_signature": False, "verify_exp": False})
        except jwt.PyJWTError as exc:
            raise RegistryApiError("LightNow CLI access token is invalid. Run `lightnow login` again.") from exc
        if not isinstance(claims, dict):
            raise RegistryApiError("LightNow CLI access token has invalid claims")
        return claims

    def access_token_expired(self) -> bool:
        try:
            payload = jwt.decode(self.access_token, options={"verify_signature": False, "verify_exp": False})
        except jwt.PyJWTError as exc:
            raise RegistryApiError("LightNow CLI access token is invalid. Run `lightnow login` again.") from exc
        exp = payload.get("exp")
        if not isinstance(exp, int | float):
            return False
        return datetime.now(UTC).timestamp() >= float(exp) - 30

    def with_tokens(self, access_token: str, refresh_token: str | None) -> "CliSession":
        raw = dict(self.raw)
        raw["access_token"] = access_token
        if refresh_token is not None:
            raw["refresh_token"] = refresh_token
        return CliSession(
            access_token=access_token,
            refresh_token=refresh_token or self.refresh_token,
            issuer=self.issuer,
            client_id=self.client_id,
            tenant_id=self.tenant_id,
            session_id=self.session_id,
            subject=self.subject,
            account_label=self.account_label,
            raw=raw,
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_windows(path.parent, directory=True)
        check_windows(path)
        if os.name != "nt":
            path.parent.chmod(0o700)
        fd, raw_tmp_path = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            text=True,
        )
        tmp_path = Path(raw_tmp_path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                protect_open_file(handle.fileno(), tmp_path)
                json.dump(self.raw, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
            if os.name != "nt":
                path.chmod(0o600)
        except Exception:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
            raise


MANAGED_CAPABILITY = "managed-connections.v1"
VERSIONED_READ_CAPABILITY = "secret-store.versioned-read.v1"
SECRET_STORE_CAPABILITY = "secret-store.operations.v1"
OAUTH_STORE_CAPABILITY = "secret-store.oauth.v1"


def managed_tool_namespace(assignment_id: str | UUID) -> str:
    try:
        identity = assignment_id if isinstance(assignment_id, UUID) else UUID(assignment_id)
    except (ValueError, TypeError, AttributeError):
        raise RegistryApiError("INVALID_MANAGED_CONTEXT") from None
    return f"ln_{identity.hex}"


class ManagedRuntime(BaseModel):
    """One response-bound bootstrap lease; never a cached bearer grant."""

    model_config = ConfigDict(frozen=True)
    schema_version: Literal[1]
    purpose: Literal["managed-discovery"]
    actor_id: UUID
    owner_type: Literal["user", "tenant"]
    owner_id: UUID
    runtime_client_id: UUID
    profile: str
    profile_id: UUID
    profile_revision: StrictInt
    assignment_id: UUID
    assignment_revision: StrictInt
    connection_id: UUID
    connection_revision: StrictInt
    credential_principal_type: Literal["user", "tenant"]
    credential_principal_id: UUID
    credential_binding_id: UUID | None = None
    credential_revision: StrictInt
    policy_revision: StrictInt
    admission_required: StrictBool
    source_sequence: StrictInt | None
    source_expires_at: StrictInt | None
    issued_at: StrictInt
    expires_at: StrictInt
    context_proof: str = Field(repr=False, min_length=1)
    reporting_proof: str | None = Field(default=None, repr=False, min_length=1, max_length=16384)
    deadline: float = Field(repr=False, exclude=True)

    @property
    def tool_namespace(self) -> str:
        return managed_tool_namespace(self.assignment_id)

    def assert_current(self) -> None:
        if (self.expires_at <= self.issued_at or self.expires_at > self.issued_at + 60
                or time() >= self.expires_at or monotonic() >= self.deadline
                or (self.owner_type == "tenant" and
                    (self.source_expires_at is None or self.expires_at > self.source_expires_at))):
            raise RegistryApiError("MANAGED_AUTHORITY_EXPIRED")


@dataclass(frozen=True)
class ResolvedRuntimeProfile:
    upstreams: list[ResolvedRuntimeUpstream]
    admission_required: bool


@dataclass(frozen=True, repr=False)
class ResolvedRuntimeUpstream:
    name: str
    config: UpstreamConfig
    server_name: str | None = None
    managed: ManagedRuntime | None = None
    contribution_inputs: dict[str, Any] | None = None


async def refresh_cli_session(
    session: CliSession,
    timeout_seconds: float,
    verify: str | bool = True,
) -> CliSession:
    if not session.refresh_token:
        raise RegistryApiError("LightNow CLI session expired. Run `lightnow login` again.")

    token_url = f"{session.issuer.rstrip('/')}/protocol/openid-connect/token"
    data = {
        "grant_type": "refresh_token",
        "client_id": session.client_id,
        "refresh_token": session.refresh_token,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds), verify=verify) as client:
        response = await client.post(token_url, data=data)
    if response.status_code >= 400:
        raise RegistryApiError("LightNow CLI session refresh failed. Run `lightnow login` again.")
    payload = response.json()
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or access_token == "":
        raise RegistryApiError("LightNow token endpoint did not return an access token")
    refresh_token = payload.get("refresh_token")
    return session.with_tokens(
        access_token,
        refresh_token if isinstance(refresh_token, str) and refresh_token else None,
    )


def validate_cli_session_binding(
    session: CliSession, *, expected_issuer: str | None, expected_subject: str | None,
) -> None:
    claims = session.token_claims()
    token_issuer = claims.get("iss")
    token_subject = claims.get("sub")

    if expected_issuer and session.issuer.rstrip("/") != expected_issuer.rstrip("/"):
        raise RegistryApiError(
            "LightNow session issuer does not match this proxy connection "
            f"(expected {expected_issuer}, got {session.issuer}). Re-sync this connection."
        )
    if expected_issuer and (
        not isinstance(token_issuer, str) or token_issuer.rstrip("/") != expected_issuer.rstrip("/")
    ):
        raise RegistryApiError(
            "LightNow access token issuer does not match this proxy connection. "
            "Log in to the expected environment and re-sync this connection."
        )
    if expected_subject and token_subject != expected_subject:
        raise RegistryApiError(
            "LightNow access token account does not match this proxy connection. "
            "Activate the intended account and re-sync this connection."
        )
    if session.subject and token_subject != session.subject:
        raise RegistryApiError("LightNow session metadata does not match its access token subject")


async def load_cli_session(
    path: Path,
    timeout_seconds: float,
    *,
    validate: Callable[[CliSession], None],
    verify: str | bool = True,
    refresh_tokens: bool = True,
    rejected_access_token: str | None = None,
    refresh: Callable[..., Awaitable[CliSession]] | None = None,
) -> CliSession:
    """Share the existing read/refresh/write lock across CLI and MCP processes.

    Callers retain their existing OIDC transport and binding checks. A rejected
    token is refreshed only if the locked file still contains that exact token.
    No caller can persist an older rotating refresh token after the lock ends.
    """
    def needs_refresh(session: CliSession) -> bool:
        return session.access_token_expired() or (
            rejected_access_token is not None and session.access_token == rejected_access_token
        )

    session = CliSession.load(path)
    validate(session)
    if refresh_tokens and needs_refresh(session):
        lock = _cli_session_file_lock(path, timeout_seconds)
        logger.info("waiting for CLI session refresh lock")
        try:
            await _acquire_file_lock(lock)
        except FileLockTimeout as exc:
            logger.warning("timed out waiting for CLI session refresh lock")
            raise RegistryApiError(
                "Timed out waiting for another LightNow process to refresh the CLI session."
            ) from exc
        except asyncio.CancelledError:
            logger.info("cancelled while waiting for CLI session refresh lock")
            raise
        try:
            session = CliSession.load(path)
            validate(session)
            if needs_refresh(session):
                logger.info("refreshing expired CLI session")
                try:
                    session = await (refresh or refresh_cli_session)(
                        session,
                        timeout_seconds,
                        verify=verify,
                    )
                except asyncio.CancelledError:
                    logger.info("CLI session refresh cancelled")
                    raise
                except Exception as exc:
                    logger.warning("CLI session refresh failed: %s", type(exc).__name__)
                    raise
                validate(session)
                session.save(path)
                logger.info("CLI session refresh completed")
            else:
                logger.info("using CLI session refreshed by another process")
        finally:
            await _release_file_lock(lock)
    return session


class RegistryApiClient:
    def __init__(
        self,
        config: RegistryApiConfig,
        runtime_secret_resolver: RuntimeSecretResolver | None = None,
        *,
        runtime_files_connection_id: str | None = None,
        report_receipt_observer: Callable[[ManagedRuntime], Awaitable[None]] | None = None,
        enable_content_inspection: bool = False,
    ):
        self.config = config
        self.runtime_secret_resolver = runtime_secret_resolver
        self.runtime_files_connection_id = runtime_files_connection_id
        self.report_receipt_observer = report_receipt_observer
        self.content_inspection_enabled = enable_content_inspection
        self._access_token: str | None = None
        self._access_token_deadline = 0.0
        self._client_credentials_key: str | None = None
        self._client_credentials_lock = asyncio.Lock()
        self._tenant_id: str | None = None
        self.runtime_client_id: str | None = None
        self.secret_worker: Any = None

    def _verify(self) -> str | bool:
        return self.config.resolved_ca_file() or True

    def _http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_seconds),
            verify=self._verify(),
        )

    async def fetch_profile_runtime_upstreams(self, profile_name: str) -> list[RuntimeUpstreamConfig]:
        headers = await self._authorization_headers()
        url = self._api_url(f"/integrations/profiles/{profile_name}/servers")
        async with self._http_client() as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
        servers = payload.get("servers") if isinstance(payload, dict) else None
        if not isinstance(servers, list):
            raise RegistryApiError("Registry profile servers response must include a servers array")

        upstreams: list[RuntimeUpstreamConfig] = []
        for item in servers:
            if not isinstance(item, dict):
                continue
            if item.get("status") != "linked":
                alias = item.get("alias") or item.get("server_name") or "unknown"
                raise RegistryApiError(f"Registry profile server {alias!r} is not linked")
            alias = item.get("alias")
            server_name = item.get("server_name")
            version = item.get("version")
            if not isinstance(alias, str) or alias == "":
                raise RegistryApiError("Registry profile server is missing alias")
            if not isinstance(server_name, str) or server_name == "":
                raise RegistryApiError(f"Registry profile server {alias!r} is missing server_name")
            if not isinstance(version, str) or version == "":
                raise RegistryApiError(f"Registry profile server {alias!r} is missing version")
            upstreams.append(
                RuntimeUpstreamConfig(
                    name=alias,
                    server=server_name,
                    version=version,
                    runtime_profile=profile_name,
                    alias=alias,
                )
            )
        return upstreams

    async def fetch_profile_upstreams(
        self, profile_name: str, principal: Principal | None,
    ) -> list[ResolvedRuntimeUpstream]:
        return (await self.fetch_profile(profile_name, principal)).upstreams

    async def fetch_profile(
        self, profile_name: str, principal: Principal | None,
    ) -> ResolvedRuntimeProfile:
        started = monotonic()
        payload = await self._fetch_profile_servers(profile_name, include_secrets=self.config.include_secrets)
        servers = payload.get("servers")
        if not isinstance(servers, list):
            raise RegistryApiError("Registry profile servers response must include a servers array")
        admission = self._admission_required(payload)
        upstreams = [
            await self._profile_server_to_upstream(item, profile_name, principal, started=started)
            for item in servers if isinstance(item, dict) and self._profile_server_enabled(item)
        ]
        return ResolvedRuntimeProfile(upstreams, admission)

    @staticmethod
    def _admission_required(payload: dict[str, Any]) -> bool:
        admission = payload.get("organization_admission")
        if admission is None:
            return False  # Older APIs can serve legacy profiles only.
        if not isinstance(admission, dict) or type(admission.get("required")) is not bool:
            raise RegistryApiError("Registry organization admission is invalid")
        return admission["required"]

    async def fetch_profile_metadata(self, profile_name: str) -> dict[str, Any]:
        return await self._fetch_profile_servers(profile_name, include_secrets=False)

    async def fetch_profile_upstream_names(self, profile_name: str) -> list[str]:
        payload = await self._fetch_profile_servers(profile_name, include_secrets=False)
        servers = payload.get("servers") if isinstance(payload, dict) else None
        if not isinstance(servers, list):
            raise RegistryApiError("Registry profile servers response must include a servers array")

        names: list[str] = []
        for item in servers:
            if not isinstance(item, dict) or not self._profile_server_enabled(item):
                continue
            alias = item.get("alias")
            if isinstance(alias, str) and alias:
                names.append(alias)
        return names

    async def fetch_profile_upstream(
        self,
        profile_name: str,
        alias: str,
        principal: Principal | None,
    ) -> ResolvedRuntimeUpstream:
        started = monotonic()
        payload = await self._fetch_profile_servers(profile_name, include_secrets=self.config.include_secrets, alias=alias)
        servers = payload.get("servers") if isinstance(payload, dict) else None
        if not isinstance(servers, list):
            raise RegistryApiError("Registry profile servers response must include a servers array")

        for item in servers:
            if isinstance(item, dict) and self._profile_server_enabled(item) and item.get("alias") == alias:
                return await self._profile_server_to_upstream(item, profile_name, principal, started=started)

        raise RegistryApiError(f"Registry profile server {alias!r} is not available")

    async def fetch_profile_call_target(
        self, profile_name: str, alias: str, namespace: str, principal: Principal | None,
    ) -> ResolvedRuntimeUpstream | None:
        """Resolve a lookup hint against current authority, never cached grants."""
        started = monotonic()
        payload = await self._fetch_profile_servers(
            profile_name, include_secrets=self.config.include_secrets, alias=alias,
        )
        servers = payload.get("servers")
        if not isinstance(servers, list):
            raise RegistryApiError("Registry profile servers response must include a servers array")
        required = self._admission_required(payload)
        # Older servers that ignore the alias filter must use the complete
        # routing validation instead of silently narrowing an ambiguous payload.
        if len(servers) != 1:
            return None
        matches = [item for item in servers if isinstance(item, dict)
                   and item.get("alias") == alias and self._profile_server_enabled(item)]
        if len(matches) != 1:
            return None
        item = matches[0]
        managed = "connection_id" in item
        actual_namespace = managed_tool_namespace(item.get("assignment_id")) if managed else alias
        if actual_namespace != namespace or (required and not managed):
            return None
        resolved = await self._profile_server_to_upstream(item, profile_name, principal, started=started)
        if managed and (resolved.managed is None or resolved.managed.tool_namespace != namespace):
            raise RegistryApiError("MANAGED_CONTEXT_MISMATCH")
        return resolved

    @staticmethod
    def _profile_server_enabled(item: dict[str, Any]) -> bool:
        client_config = item.get("client_config")
        return not (isinstance(client_config, dict) and client_config.get("enabled") is False)

    @asynccontextmanager
    async def discovery_scope(self, managed: ManagedRuntime) -> AsyncIterator[None]:
        """Coordinate metadata writers, never business calls or cached grants."""
        managed.assert_current()
        root = Path(self.config.resolved_runtime_files_dir())
        directory = root / ".discovery-locks"
        for item in (root, directory):
            item.mkdir(mode=0o700, parents=True, exist_ok=True)
            if item.is_symlink() or not item.is_dir():
                raise RegistryApiError("INVALID_DISCOVERY_LOCK_DIRECTORY")
            check_windows(item, directory=True)
            if os.name != "nt":
                item.chmod(0o700)
        identity = json.dumps([str(self.config.base_url).rstrip("/"), str(managed.actor_id), str(managed.owner_id),
                               str(managed.runtime_client_id), str(managed.assignment_id)])
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        # Each acquisition needs its own instance: FileLock is reentrant. Keep
        # the stable lock file so another process cannot acquire a new inode.
        lock = FileLock(str(directory / f"{key}.lock"), thread_local=False,
                        timeout=max(0, min(self.config.timeout_seconds, managed.deadline - monotonic())))
        try:
            await _acquire_file_lock(lock)
        except FileLockTimeout as exc:
            managed.assert_current()
            raise RegistryApiError("MANAGED_DISCOVERY_BUSY") from exc
        try:
            managed.assert_current()
            yield
        finally:
            await _release_file_lock(lock)

    async def fetch_discovery(self, managed: ManagedRuntime, attempt_id: str) -> dict[str, Any]:
        managed.assert_current()
        headers = await self._authorization_headers()
        url = self._api_url(f"/integrations/connections/{managed.connection_id}/tool-discoveries/{UUID(attempt_id)}")
        async with self._http_client() as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
        managed.assert_current()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("id") != attempt_id or not response.headers.get("ETag"):
            raise RegistryApiError("INVALID_DISCOVERY_RESPONSE")
        for field in ("connection_id", "connection_revision", "profile_id", "profile_revision", "policy_revision", "profile",
                      "assignment_id", "assignment_revision", "runtime_client_id", "credential_binding_id", "credential_revision"):
            expected = getattr(managed, field)
            if isinstance(expected, UUID):
                expected = str(expected)
            if field not in data or type(data[field]) is not type(expected) or data[field] != expected:
                raise RegistryApiError("MANAGED_CONTEXT_MISMATCH")
        return {**data, "etag": response.headers["ETag"]}

    async def authorize_inventory(
        self, managed: ManagedRuntime, inventory: ToolInventory, original_tool_name: str | None = None,
        *, observed: Callable[[str], None] | None = None, reported: Callable[[str], None] | None = None,
        inspected: Callable[[McpContentContext], None] | None = None,
    ) -> set[str]:
        async with self.discovery_scope(managed):
            managed.assert_current()
            headers = await self._authorization_headers()
            base = self._api_url(f"/integrations/connections/{managed.connection_id}/tool-discoveries")
            async with self._http_client() as client:
                response = await client.post(base, headers=headers, json={
                    "profile": managed.profile, "assignment_id": str(managed.assignment_id),
                    "runtime_client_id": str(managed.runtime_client_id),
                })
                response.raise_for_status()
                created = response.json()
                try:
                    attempt_id = str(UUID(created["data"]["id"]))
                    etag = response.headers["ETag"]
                except (KeyError, TypeError, ValueError):
                    raise RegistryApiError("INVALID_DISCOVERY_RESPONSE") from None
            return await self.report_inventory(managed, inventory, attempt_id, etag, original_tool_name,
                                               observed=observed, reported=reported, inspected=inspected)

    async def report_discovery(
        self, managed: ManagedRuntime, attempt_id: str, etag: str, report: dict[str, Any],
    ) -> dict[str, Any]:
        managed.assert_current()
        headers = await self._authorization_headers()
        headers["X-LightNow-Runtime-Capabilities"] = ",".join(self.runtime_capabilities())
        headers["X-LightNow-Runtime-Client"] = str(managed.runtime_client_id)
        url = self._api_url(f"/integrations/connections/{managed.connection_id}/tool-discoveries/{UUID(attempt_id)}")
        async with self._http_client() as client:
            response = await client.put(url, headers={**headers, "If-Match": etag}, json={**report, "context_proof": managed.context_proof})
            response.raise_for_status()
            payload = response.json()
        managed.assert_current()
        if not isinstance(payload, dict):
            raise RegistryApiError("INVALID_DISCOVERY_RESPONSE")
        return payload

    async def report_inventory(
        self, managed: ManagedRuntime, inventory: ToolInventory, attempt_id: str, etag: str,
        original_tool_name: str | None = None, *, observed: Callable[[str], None] | None = None,
        reported: Callable[[str], None] | None = None,
        inspected: Callable[[McpContentContext], None] | None = None,
        prepare_contribution: bool = False, contribution_template: Any = None, contribution_inputs: Any = None,
    ) -> set[str]:
        report = {"status": "complete", "page_count": inventory.page_count, "duration_ms": inventory.duration_ms,
                  "tools": [tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in inventory.tools]}
        if prepare_contribution:
            report["setup_preview"] = sanitized_setup_preview(contribution_template, contribution_inputs)
        if original_tool_name is not None:
            report["original_tool_name"] = original_tool_name
            if managed.reporting_proof is not None:
                report["reporting_proof"] = managed.reporting_proof
        authorization = (await self.report_discovery(managed, attempt_id, etag, report)).get("authorization")
        if (not isinstance(authorization, dict) or authorization.get("schema_version") != 1
                or type(authorization.get("expires_at")) is not int or authorization["expires_at"] != managed.expires_at
                or not isinstance(authorization.get("allowed_tools"), list)
                or not all(isinstance(name, str) for name in authorization["allowed_tools"])):
            raise RegistryApiError("INVALID_TOOL_AUTHORIZATION")
        allowed = set(authorization["allowed_tools"])
        if not allowed.issubset({tool.name for tool in inventory.tools}):
            raise RegistryApiError("INVALID_TOOL_AUTHORIZATION")
        if observed is not None:
            observed(attempt_id)
        if original_tool_name is not None:
            decision = authorization.get("requested_tool")
            if not isinstance(decision, dict) or decision.get("name") != original_tool_name:
                raise RegistryApiError("INVALID_TOOL_AUTHORIZATION")
            proof = authorization.get("reporting_proof")
            if proof is not None and (not isinstance(proof, str) or not proof or len(proof) > 16384):
                raise RegistryApiError("INVALID_TOOL_AUTHORIZATION")
            if decision.get("allowed") is not True or original_tool_name not in allowed:
                reason = decision.get("reason_code")
                if not isinstance(reason, str) or reason not in MANAGED_DENIAL_REASONS:
                    raise RegistryApiError("INVALID_TOOL_AUTHORIZATION")
                if proof is not None and reported is not None:
                    reported(proof)
                raise ManagedToolDenied(reason)
            if proof is not None and reported is not None:
                reported(proof)
            if inspected is not None:
                try:
                    context = parse_content_inspection(authorization.get("content_inspection"))
                    if context.required and (not self.content_inspection_enabled or proof is None):
                        raise McpInspectionUnavailable()
                except McpInspectionUnavailable:
                    raise RegistryApiError("MCP_INSPECTION_UNAVAILABLE") from None
                inspected(context)
        managed.assert_current()
        return allowed

    async def managed_report_identity(self, *, refresh_tokens: bool = True) -> tuple[str, str, str]:
        if not self.config.use_cli_session:
            raise RegistryApiError("MANAGED_REPORT_SESSION_REQUIRED")
        session = await self._cli_session(refresh_tokens=refresh_tokens)
        claims = session.token_claims()
        issuer, subject = claims.get("iss"), claims.get("sub")
        if (not isinstance(issuer, str) or issuer.rstrip("/") != session.issuer.rstrip("/")
                or not isinstance(subject, str) or not subject):
            raise RegistryApiError("MANAGED_REPORT_SESSION_REQUIRED")
        return self._api_url("/integrations/runtime-events"), issuer.rstrip("/"), subject

    async def post_managed_runtime_event(self, payload: dict[str, Any], identity: tuple[str, str, str]) -> None:
        # Re-read after refresh/account switches; never use the currently selected
        # tenant to relabel historical facts. Registry derives it from the receipt.
        if await self.managed_report_identity() != identity:
            raise RegistryApiError("MANAGED_REPORT_SUBJECT_CHANGED")
        session = await self._cli_session()
        claims = session.token_claims()
        if (claims.get("sub") != identity[2] or claims.get("iss", "").rstrip("/") != identity[1]):
            raise RegistryApiError("MANAGED_REPORT_SUBJECT_CHANGED")
        async with self._http_client() as client:
            response = await client.post(identity[0], headers={"Authorization": f"Bearer {session.access_token}"}, json=payload)
            response.raise_for_status()
            record = response.json()
            event = record.get("event") if isinstance(record, dict) else None
            if (response.status_code != 201 or not isinstance(event, dict)
                    or any(event.get(key) != payload[key] for key in ("schema_version", "id", "call_id", "phase"))):
                raise RegistryApiError("INVALID_RUNTIME_REPORT_RESPONSE")

    async def post_runtime_event(self, payload: dict[str, Any]) -> None:
        headers = await self._authorization_headers()
        url = self._api_url("/integrations/runtime-events")
        async with self._http_client() as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()

    def runtime_capabilities(self) -> list[str]:
        capabilities = [MANAGED_CAPABILITY]
        if self.content_inspection_enabled:
            _, verified = initialize_inspection()
            capabilities.extend((MCP_CONTENT_CAPABILITY, *verified))
        if self.runtime_secret_resolver is not None:
            capabilities.append(VERSIONED_READ_CAPABILITY)
        if self.secret_worker is not None and self.secret_worker.active:
            capabilities.append(SECRET_STORE_CAPABILITY)
            if self.secret_worker.oauth_executor is not None:
                capabilities.append(OAUTH_STORE_CAPABILITY)
        return capabilities

    async def secret_worker_authorization(
        self, connector_id: str | None, runtime_client_id: str | None,
    ) -> tuple[tuple[str, ...], dict[str, str]]:
        """Fresh consistency binding; the Registry still verifies and authorizes every JWT."""
        expected_issuer = self.config.expected_issuer
        if not expected_issuer:
            raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH")
        if connector_id is None:
            if not self.config.use_cli_session or not self.config.expected_subject:
                raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH")
            session = await self._cli_session()
            if self.config.cli_tenant_id or session.tenant_id or session.raw.get("context_type") == "tenant":
                raise RegistryApiError("SECRET_WORKER_PERSONAL_CONTEXT_REQUIRED")
            claims = session.token_claims()
            if claims.get("azp") != session.client_id:
                raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH")
            token, client_id = session.access_token, session.client_id
            executor_id = runtime_client_id or "unregistered"
            kind = "personal_proxy"
        else:
            if self.config.use_cli_session or self.config.client_secret or not self.config.client_private_key_file:
                raise RegistryApiError("SECRET_WORKER_MACHINE_REQUIRED")
            token = await self._client_credentials_token()
            try:
                claims = jwt.decode(token or "", options={"verify_signature": False, "verify_exp": False})
            except jwt.PyJWTError:
                raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH") from None
            client_id = self.config.client_id
            if (claims.get("azp") != client_id
                    or SECRET_STORE_CAPABILITY not in str(claims.get("scope", "")).split()):
                raise RegistryApiError("SECRET_WORKER_MACHINE_REQUIRED")
            executor_id, kind = connector_id, "org_connector"
        issuer, subject = claims.get("iss"), claims.get("sub")
        if (not isinstance(issuer, str) or issuer.rstrip("/") != expected_issuer.rstrip("/")
                or not isinstance(subject, str) or not subject or not isinstance(client_id, str)):
            raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH")
        identity = (str(self.config.base_url).rstrip("/"), issuer.rstrip("/"), subject, client_id, kind, executor_id)
        return identity, {"Authorization": f"Bearer {token}"}

    async def secret_operation_request(
        self, path: str, payload: dict[str, Any], identity: tuple[str, ...],
        *, connector_id: str | None, runtime_client_id: str | None,
    ) -> dict[str, Any]:
        current, headers = await self.secret_worker_authorization(connector_id, runtime_client_id)
        if current != identity:
            raise RegistryApiError("SECRET_WORKER_IDENTITY_MISMATCH")
        headers["X-LightNow-Runtime-Capabilities"] = ",".join(self.runtime_capabilities())
        async with self._http_client() as client:
            response = await client.post(self._api_url(path), headers=headers, json=payload)
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict) or "data" not in result:
            raise RegistryApiError("INVALID_SECRET_OPERATION_RESPONSE")
        return result

    async def native_client_management(
        self, method: str, path: str, *, payload: dict[str, Any] | None = None, etag: str | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        """Ordinary named-session management only; never use an AI gateway key."""
        if not self.config.use_cli_session or not self.config.cli_session_path:
            raise RegistryApiError("NAMED_CLI_SESSION_REQUIRED")
        headers = await self._authorization_headers()
        if etag is not None:
            headers["If-Match"] = etag
        async with self._http_client() as client:
            response = await client.request(method, self._api_url(path), headers=headers, json=payload)
        if response.status_code >= 400:
            # Neither provider response bodies nor one-time key material belong
            # in an exception, log, diagnostic or ordinary CLI output.
            raise RegistryApiError(f"NATIVE_MANAGEMENT_HTTP_{response.status_code}")
        if method == "DELETE" and response.status_code == 204:
            return {}, response.headers.get("etag")
        try:
            value = response.json()
        except ValueError:
            raise RegistryApiError("INVALID_NATIVE_MANAGEMENT_RESPONSE") from None
        if not isinstance(value, dict):
            raise RegistryApiError("INVALID_NATIVE_MANAGEMENT_RESPONSE")
        return value, response.headers.get("etag")

    async def register_native_device_client(
        self, installation_id: str, client_instance_id: str, *, hostname: str, platform: str, name: str,
    ) -> dict[str, Any]:
        # Same existing registration endpoint and binding slot. No MCP profile
        # lookup, runner claim, capability, attach operation or presence lease.
        installation, client = str(UUID(installation_id)), str(UUID(client_instance_id))
        value, _ = await self.native_client_management(
            "PUT", f"/integrations/devices/{installation}/clients/{client}",
            payload={"device": {"reported_hostname": hostname, "platform": platform},
                     "client": {"name": name, "profile": "default"}},
        )
        return value

    async def native_device_name(self, device_id: str, name: str) -> dict[str, Any]:
        value, _ = await self.native_client_management(
            "PATCH", f"/integrations/devices/{UUID(device_id)}", payload={"display_name": name},
        )
        return value

    async def ai_client_credential(
        self, method: str, device_id: str, runtime_client_id: str, *, etag: str | None = None,
        expires_at: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        if method not in {"GET", "PUT", "DELETE"} or (method != "GET" and etag is None):
            raise RegistryApiError("INVALID_AI_CREDENTIAL_OPERATION")
        if (method == "PUT") != (expires_at is not None):
            raise RegistryApiError("INVALID_AI_CREDENTIAL_OPERATION")
        value, response_etag = await self.native_client_management(
            method, f"/integrations/devices/{UUID(device_id)}/clients/{UUID(runtime_client_id)}/ai-gateway-credential",
            payload={"expires_at": expires_at} if method == "PUT" else None, etag=etag,
        )
        if (not isinstance(response_etag, str) or not 2 <= len(response_etag) <= 256
                or not response_etag.startswith('"') or not response_etag.endswith('"')
                or any(ord(char) < 33 or ord(char) > 126 for char in response_etag)):
            raise RegistryApiError("INVALID_AI_CREDENTIAL_ETAG")
        return value, response_etag

    async def post_device_heartbeat(
        self,
        installation_id: str,
        client_instance_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Post one observed device heartbeat using the current CLI scope."""
        headers = await self._authorization_headers()
        url = self._api_url(f"/integrations/devices/{installation_id}/clients/{client_instance_id}/heartbeat")
        async with self._http_client() as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict):
            raise RegistryApiError("Registry device heartbeat response must be a JSON object")
        return result

    async def disconnect_device_presence(
        self, installation_id: str, client_instance_id: str, session_id: str
    ) -> None:
        headers = await self._authorization_headers()
        url = self._api_url(
            f"/integrations/devices/{installation_id}/clients/{client_instance_id}/presence/{session_id}"
        )
        async with self._http_client() as client:
            response = await client.delete(url, headers=headers)
            if response.status_code != 404:  # Older registries use expiry only.
                response.raise_for_status()

    async def _fetch_profile_servers(
        self, profile_name: str, include_secrets: bool, *, alias: str | None = None,
    ) -> dict[str, Any]:
        headers = await self._authorization_headers()
        if include_secrets:
            if self.secret_worker is not None and self.secret_worker.active:
                await self.secret_worker_authorization(None, self.runtime_client_id)
            headers["X-LightNow-Runtime-Capabilities"] = ",".join(self.runtime_capabilities())
            if self.runtime_client_id is not None:
                headers["X-LightNow-Runtime-Client"] = self.runtime_client_id
        url = self._api_url(f"/integrations/profiles/{profile_name}/servers")
        params = {"include": "secrets"} if include_secrets else {}
        if alias is not None:
            params["alias"] = alias
        async with self._http_client() as client:
            response = await client.get(url, headers=headers, params=params)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise RegistryApiError("Registry profile servers response must be a JSON object")
        return payload

    async def _profile_server_to_upstream(
        self,
        item: dict[str, Any],
        profile_name: str,
        principal: Principal | None,
        *, started: float | None = None,
    ) -> ResolvedRuntimeUpstream:
        alias = item.get("alias")
        server_name = item.get("server_name")
        status = item.get("status")
        if not isinstance(alias, str) or alias == "":
            raise RegistryApiError("Registry profile server is missing alias")
        if "connection_id" in item:
            managed_data = item.get("managed")
            client_config = item.get("client_config")
            if status != "linked" or not isinstance(managed_data, dict) or not isinstance(client_config, dict):
                raise RegistryApiError("MANAGED_RUNTIME_NOT_READY")
            try:
                managed = ManagedRuntime.model_validate({**managed_data, "deadline": 0})
                remaining = min(managed.expires_at - time(), managed.expires_at - managed.issued_at)
                managed = managed.model_copy(update={"deadline": (started if started is not None else monotonic()) + max(0, remaining)})
            except ValidationError:
                raise RegistryApiError("INVALID_MANAGED_CONTEXT") from None
            if (str(managed.runtime_client_id) != self.runtime_client_id or managed.profile != profile_name
                    or str(managed.connection_id) != item.get("connection_id")
                    or str(managed.assignment_id) != item.get("assignment_id")):
                raise RegistryApiError("MANAGED_CONTEXT_MISMATCH")
            managed.assert_current()
            if self.report_receipt_observer is not None:
                await self.report_receipt_observer(managed)
            client_config = await self._resolve_profile_client_config(item, client_config)
            managed.assert_current()
            return ResolvedRuntimeUpstream(
                name=alias,
                config=self._profile_client_upstream_config(
                    alias, client_config, runtime_files_root=self.config.resolved_runtime_files_dir(),
                    runtime_files_namespace=self._runtime_files_namespace(profile_name, str(managed.connection_id), str(managed.assignment_id)),
                ),
                managed=managed,
                contribution_inputs=item.get("context", {}).get("contribution_inputs") if isinstance(item.get("context"), dict) else None,
            )
        if not isinstance(server_name, str) or server_name == "":
            raise RegistryApiError(f"Registry profile server {alias!r} is missing server_name")

        if status == "linked":
            version = item.get("version")
            if not isinstance(version, str) or version == "":
                raise RegistryApiError(f"Registry profile server {alias!r} is missing version")

            client_config = item.get("client_config")
            if isinstance(client_config, dict):
                resolved_client_config = await self._resolve_profile_client_config(item, client_config)
                return ResolvedRuntimeUpstream(
                    name=alias,
                    config=self._profile_client_upstream_config(
                        alias,
                        resolved_client_config,
                        runtime_files_root=self.config.resolved_runtime_files_dir(),
                        runtime_files_namespace=self._runtime_files_namespace(profile_name, server_name, alias),
                    ),
                    server_name=server_name,
                )

            # Backward-compatible fallback for older Registry API responses
            # that do not yet expose a runnable profile client_config.
            resolved = await self.resolve_upstream(
                RuntimeUpstreamConfig(
                    name=alias,
                    server=server_name,
                    version=version,
                    runtime_profile=profile_name,
                    alias=alias,
                ),
                principal,
            )
            return ResolvedRuntimeUpstream(
                name=resolved.name,
                config=resolved.config,
                server_name=server_name,
            )

        if status == "custom":
            client_config = item.get("client_config")
            if not isinstance(client_config, dict):
                raise RegistryApiError(f"Custom profile server {alias!r} is missing client_config")
            client_config = await self._resolve_profile_client_config(item, client_config)
            return ResolvedRuntimeUpstream(
                name=alias,
                config=self._profile_client_upstream_config(
                    alias,
                    client_config,
                    runtime_files_root=self.config.resolved_runtime_files_dir(),
                    runtime_files_namespace=self._runtime_files_namespace(profile_name, server_name, alias),
                ),
                server_name=server_name,
            )

        raise RegistryApiError(f"Registry profile server {alias!r} is not runnable")

    def _profile_client_upstream_config(
        self,
        alias: str,
        client_config: dict[str, Any],
        *,
        runtime_files_root: str,
        runtime_files_namespace: str,
    ) -> UpstreamConfig:
        try:
            return upstream_config_from_client_config(
                client_config,
                runtime_files_root=runtime_files_root,
                runtime_files_namespace=runtime_files_namespace,
            )
        except ValidationError as exc:
            # Pydantic includes rejected input values in its rendered error.
            # Runtime file content is never safe diagnostic material.
            raise RegistryApiError(f"Registry profile server {alias!r} has an invalid client configuration") from exc

    async def _resolve_profile_client_config(
        self,
        item: dict[str, Any],
        client_config: dict[str, Any],
    ) -> dict[str, Any]:
        """Overlay runtime-only secrets onto the canonical profile config."""
        context = item.get("context")
        if not isinstance(context, dict):
            return client_config
        if not context.get("external_secret_bindings"):
            return client_config
        if self.runtime_secret_resolver is None:
            raise RegistryApiError("RUNTIME_SECRET_RESOLVER_REQUIRED")

        probe_request = context.get("probe_request")
        if not isinstance(probe_request, dict):
            raise RegistryApiError("Registry profile runtime context has no probe_request")

        client_transport = _canonical_runtime_transport(client_config.get("transport") or "stdio")
        context_transport = _canonical_runtime_transport(probe_request.get("transport"))
        if client_transport is None or context_transport is None or client_transport != context_transport:
            raise RegistryApiError(
                "Registry profile client_config transport "
                f"{client_config.get('transport') or 'stdio'!r} does not match runtime context transport "
                f"{probe_request.get('transport')!r}"
            )

        resolved_context = await self.runtime_secret_resolver.resolve_context(context)
        probe_request = resolved_context["probe_request"]

        resolved = dict(client_config)
        transport = probe_request.get("transport")
        if transport == "stdio" and isinstance(probe_request.get("stdio"), dict):
            stdio = probe_request["stdio"]
            resolved["env"] = {
                **_string_map(resolved.get("env")),
                **_string_map(stdio.get("env")),
            }
        elif transport in {"http", "sse"} and isinstance(probe_request.get(transport), dict):
            remote = probe_request[transport]
            resolved["headers"] = {
                **_string_map(resolved.get("headers")),
                **_string_map(remote.get("headers")),
            }
        else:
            raise RegistryApiError("Registry profile runtime context does not match client_config transport")

        return resolved

    async def resolve_upstream(
        self,
        upstream: RuntimeUpstreamConfig,
        principal: Principal | None,
    ) -> ResolvedRuntimeUpstream:
        context = await self.fetch_runtime_context(upstream, principal)
        if self.runtime_secret_resolver is not None:
            context = await self.runtime_secret_resolver.resolve_context(context)
        try:
            return ResolvedRuntimeUpstream(
                name=upstream.name,
                config=upstream_config_from_runtime_context(
                    context,
                    upstream,
                    runtime_files_root=self.config.resolved_runtime_files_dir(),
                    runtime_files_namespace=self._runtime_files_namespace(
                        upstream.runtime_profile,
                        upstream.server,
                        upstream.alias or upstream.name,
                    ),
                ),
                server_name=upstream.server,
            )
        except (KeyError, TypeError, ValidationError, ValueError) as exc:
            raise RegistryApiError(
                f"Registry runtime context for {upstream.server}:{upstream.version} is not usable"
            ) from exc

    async def fetch_runtime_context(
        self,
        upstream: RuntimeUpstreamConfig,
        principal: Principal | None,
    ) -> dict[str, Any]:
        headers = await self._authorization_headers()
        params = {
            "profile": upstream.runtime_profile,
        }
        if upstream.alias:
            params["alias"] = upstream.alias
        if self.config.include_secrets:
            params["include"] = "secrets"
        if upstream.scope_type is not None:
            params["scopeType"] = upstream.scope_type
        elif not self.config.use_cli_session:
            params["scopeType"] = self.config.default_scope_type
        if upstream.transport:
            params["transport"] = _registry_transport(upstream.transport)
        params["consumer"] = "local-runner"
        scope_id = self._scope_id(upstream, principal)
        if scope_id:
            params["scopeId"] = scope_id

        server_name = quote(upstream.server, safe="")
        version = quote(upstream.version, safe="")
        url = self._api_url(f"/servers/{server_name}/versions/{version}/context")
        async with self._http_client() as client:
            response = await client.get(url, params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict):
            raise RegistryApiError("Registry runtime context response must be a JSON object")
        return payload

    def _runtime_files_namespace(self, profile_name: str, server_name: str, alias: str) -> str:
        connection = self.runtime_files_connection_id or "unbound"
        identity = self.config.expected_subject or self.config.cli_tenant_id or "local"
        return "|".join((str(self.config.base_url), identity, connection, profile_name, server_name, alias))

    async def _authorization_headers(self) -> dict[str, str]:
        if self.config.use_cli_session:
            return await self.cli_authorization_headers()

        token = await self._client_credentials_token()
        if token is None:
            return {}
        return {"Authorization": f"Bearer {token}"}

    async def cli_authorization_headers(self) -> dict[str, str]:
        if not self.config.use_cli_session:
            raise RegistryApiError("LightNow CLI session required")
        session = await self._cli_session()
        headers = {"Authorization": f"Bearer {session.access_token}"}
        tenant_id = self.config.cli_tenant_id or session.tenant_id
        if tenant_id:
            headers["X-Tenant"] = tenant_id
        return headers

    async def _cli_session(self, *, refresh_tokens: bool = True) -> "CliSession":
        configured_path = self.config.cli_session_path or self.config.cli_config_path
        session = await load_cli_session(
            Path(os.path.expanduser(configured_path)),
            self.config.timeout_seconds,
            validate=self._validate_cli_session_binding,
            verify=self._verify(),
            refresh_tokens=refresh_tokens,
        )
        self._tenant_id = session.tenant_id
        return session

    def _validate_cli_session_binding(self, session: CliSession) -> None:
        validate_cli_session_binding(
            session, expected_issuer=self.config.expected_issuer, expected_subject=self.config.expected_subject,
        )

    async def _client_credentials_token(self) -> str | None:
        if self.config.token_url is None or not self.config.client_id:
            return None
        private_key = None
        if self.config.client_private_key_file:
            try:
                key_file = Path(os.path.expandvars(self.config.client_private_key_file)).expanduser()
                private_key = key_file.read_text()
            except OSError:
                raise RegistryApiError("Connector client authentication key is unavailable") from None
        elif not self.config.client_secret:
            return None

        data = {
            "grant_type": "client_credentials",
            "client_id": self.config.client_id,
        }
        if private_key is None:
            data["client_secret"] = self.config.resolved_client_secret() or ""
        if self.config.audience:
            data["audience"] = self.config.audience
        if self.config.client_scope:
            data["scope"] = self.config.client_scope

        credentials_key = hashlib.sha256(json.dumps(
            [str(self.config.token_url), data, private_key, self.config.client_key_id], sort_keys=True,
        ).encode()).hexdigest()
        async with self._client_credentials_lock:
            if (self._access_token is not None and self._client_credentials_key == credentials_key
                    and monotonic() < self._access_token_deadline):
                return self._access_token
            self._access_token = None
            self._access_token_deadline = 0.0
            started = monotonic()
            if private_key is not None:
                # Standard RFC7523 client authentication; access tokens are
                # issued only by the configured authorization server.
                async with AsyncOAuth2Client(
                    self.config.client_id, private_key, token_endpoint_auth_method="private_key_jwt",
                    verify=self._verify(), timeout=self.config.timeout_seconds, follow_redirects=False,
                ) as client:
                    client.register_client_auth_method(PrivateKeyJWT(
                        str(self.config.token_url), headers={"kid": self.config.client_key_id}, alg="RS256",
                    ))
                    payload = await client.fetch_token(str(self.config.token_url), **data)
            else:
                async with self._http_client() as client:
                    response = await client.post(str(self.config.token_url), data=data)
                    response.raise_for_status()
                    payload = response.json()
            token = payload.get("access_token")
            if not isinstance(token, str) or token == "":
                raise RegistryApiError("Registry token endpoint did not return an access_token")
            lifetime = payload.get("expires_in")
            if lifetime is not None:
                if type(lifetime) is not int or lifetime <= 0:
                    raise RegistryApiError("Registry token endpoint returned an invalid expires_in")
                if monotonic() >= started + lifetime:
                    raise RegistryApiError("Registry token endpoint returned an expired access_token")
                # An unknown lifetime is never cached; known tokens renew early.
                self._access_token_deadline = started + lifetime - min(30, lifetime / 10)
            self._access_token = token
            self._client_credentials_key = credentials_key
            return token

    def _scope_id(self, upstream: RuntimeUpstreamConfig, principal: Principal | None) -> str | None:
        if upstream.scope_id:
            return upstream.scope_id

        scope_type = upstream.scope_type or self.config.default_scope_type
        if scope_type == "system" or principal is None:
            if upstream.scope_id:
                return upstream.scope_id
            return None
        claim = self.config.user_scope_claim if scope_type == "user" else self.config.tenant_scope_claim
        value = principal.claims.get(claim)
        return value if isinstance(value, str) and value != "" else None

    def _api_url(self, path: str) -> str:
        base_url = str(self.config.base_url).rstrip("/")
        if base_url.endswith("/v0.1"):
            return f"{base_url}{path}"
        return f"{base_url}/v0.1{path}"


def upstream_config_from_runtime_context(
    context: dict[str, Any],
    upstream: RuntimeUpstreamConfig,
    *,
    runtime_files_root: str | None = None,
    runtime_files_namespace: str | None = None,
) -> UpstreamConfig:
    probe_request = context["probe_request"]
    transport = probe_request["transport"]
    timeout_seconds = upstream.timeout_seconds or 30.0

    if transport == "http":
        http_config = probe_request["http"]
        return UpstreamConfig(
            transport="streamable-http",
            url=http_config["url"],
            headers=_string_map(http_config.get("headers")),
            timeout_seconds=timeout_seconds,
        )

    if transport == "stdio":
        stdio_config = probe_request["stdio"]
        return UpstreamConfig(
            transport="stdio",
            command=stdio_config["cmd"],
            args=_string_list(stdio_config.get("args")),
            env=_string_map(stdio_config.get("env")),
            timeout_seconds=timeout_seconds,
            runtime_files=_runtime_file_list(context.get("runtime_files")),
            runtime_files_root=runtime_files_root,
            runtime_files_namespace=runtime_files_namespace,
        )

    if transport == "sse":
        raise RegistryApiError("SSE runtime contexts are not supported by this proxy yet")

    raise RegistryApiError(f"unsupported Registry runtime transport: {transport}")


def upstream_config_from_client_config(
    client_config: dict[str, Any],
    *,
    runtime_files_root: str | None = None,
    runtime_files_namespace: str | None = None,
) -> UpstreamConfig:
    transport = client_config.get("transport") or "stdio"
    timeout_seconds = _timeout_seconds(client_config)

    if transport in {"http", "streamable-http"}:
        url = client_config.get("url")
        if not isinstance(url, str) or url == "":
            raise RegistryApiError("HTTP custom server config is missing url")
        return UpstreamConfig(
            transport="streamable-http",
            url=url,
            headers=_string_map(client_config.get("headers")),
            timeout_seconds=timeout_seconds,
        )

    if transport == "stdio":
        command = client_config.get("command")
        if not isinstance(command, str) or command == "":
            raise RegistryApiError("stdio custom server config is missing command")
        cwd = client_config.get("cwd") or client_config.get("working_directory")
        return UpstreamConfig(
            transport="stdio",
            command=command,
            args=_string_list(client_config.get("args")),
            env=_string_map(client_config.get("env")),
            cwd=cwd if isinstance(cwd, str) and cwd else None,
            timeout_seconds=timeout_seconds,
            runtime_files=_runtime_file_list(client_config.get("runtime_files")),
            runtime_files_root=runtime_files_root,
            runtime_files_namespace=runtime_files_namespace,
        )

    raise RegistryApiError(f"unsupported custom server transport: {transport}")


def _timeout_seconds(client_config: dict[str, Any]) -> float:
    for key in ("tool_timeout_sec", "startup_timeout_sec"):
        value = client_config.get(key)
        if isinstance(value, int | float) and value > 0:
            return float(value)
    value = client_config.get("startup_timeout_ms")
    if isinstance(value, int | float) and value > 0:
        return float(value) / 1000
    return 30.0


def _registry_transport(transport: str) -> str:
    if transport == "streamable-http":
        return "streamable-http"
    return transport


def _canonical_runtime_transport(value: Any) -> str | None:
    if value in {"http", "streamable-http"}:
        return "http"
    if value in {"stdio", "sse"}:
        return str(value)
    return None


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _runtime_file_list(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise RegistryApiError("runtime_files must be an array of file objects")
    return [dict(item) for item in value]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]
