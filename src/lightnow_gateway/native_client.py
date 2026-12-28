"""Per-process AI transport and the existing Registry device presence lease."""

import asyncio
import json
import logging
import os
import secrets
import socket
from contextlib import asynccontextmanager, nullcontext, suppress
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4, uuid5

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from lightnow_proxy.registry import RegistryApiClient

from .transport_contract import CLIENT_BINDING_HEADER, LOCAL_TOKEN_HEADER, TARGET_ID, client_binding

CODEX_PREFIX = "/backend-api/codex"
FILTERED_CODEX_PREFIX = "/filtered" + CODEX_PREFIX
# Codex otherwise replays even terminal policy denials as interrupted streams.
CODEX_RETRY_LIMITS = ("request_max_retries = 0", "stream_max_retries = 0")
# Codex replays the summary. Never interpolate protected values into Markdown code.
CODEX_COMPACT_CONFIG = (
    'compact_prompt = "Summarize this conversation for the next assistant. Preserve decisions, '
    'constraints, user preferences, essential examples and pending steps. Write concise plain text only, '
    'without Markdown, backticks, links or code. Keep any bracketed P2 identifiers exactly as written, '
    'on separate lines."'
)
LOCAL_TOKEN_VAR = "LIGHTNOW_CODEX_LOOPBACK_TOKEN"
DESKTOP_TOKEN_VAR = "LIGHTNOW_CLAUDE_DESKTOP_LOOPBACK_TOKEN"
CLAUDE_ALTERNATE_PROVIDER_FLAGS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
)
RENEW_INTERVAL = 120
LOG = logging.getLogger(__name__)
HOP_HEADERS = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization", b"te", b"trailer",
    b"transfer-encoding", b"upgrade", b"host", b"forwarded", b"cookie", b"set-cookie", b"proxy-connection",
}


class NativeClient(StrEnum):
    CODEX = "codex"
    CLAUDE = "claude-code"
    CLAUDE_DESKTOP = "claude-desktop"


class ClientPresence:
    def __init__(self, registry: RegistryApiClient, installation: UUID, platform: str, hostname: str, client: NativeClient):
        self.registry = registry
        self.client = client
        self.installation_id = str(installation)
        self.client_id = str(uuid5(installation, f"ai-gateway:{client}:default"))
        self.session_id = str(uuid4())
        self.device = {"reported_hostname": hostname, "platform": platform}
        self.binding: tuple[str, datetime] | None = None
        self.warning = False

    def active_binding(self) -> str | None:
        if self.binding is None or self.binding[1] <= datetime.now(UTC):
            self.binding = None
            return None
        return self.binding[0]

    async def renew(self) -> None:
        try:
            async with asyncio.timeout(5):
                result = await self.registry.post_device_heartbeat(
                    self.installation_id,
                    self.client_id,
                    {
                        "ai_gateway_session": True,
                        "presence_session_id": self.session_id,
                        "device": self.device,
                        "client": {"name": self.client.value, "profile": "default"},
                    },
                )
            lease = result["ai_gateway_binding"]
            token = client_binding(lease["token"])
            expires = datetime.fromisoformat(lease["expires_at"])
            if token is None or expires.tzinfo is None or expires <= datetime.now(UTC):
                raise ValueError("Invalid device binding")
        except Exception:
            if not self.warning:
                LOG.warning("LightNow could not renew %s device presence. Device attribution may be unavailable.", self.client)
            self.warning = True
        else:
            self.binding = (token, expires)
            self.warning = False

    async def run(self) -> None:
        while True:
            await asyncio.sleep(RENEW_INTERVAL)
            await self.renew()

    async def disconnect(self) -> None:
        self.binding = None
        try:
            async with asyncio.timeout(3):
                await self.registry.disconnect_device_presence(self.installation_id, self.client_id, self.session_id)
        except Exception:
            LOG.warning("LightNow could not release %s device presence. The lease will expire automatically.", self.client)


def gateway_origin(value: str) -> httpx.URL:
    origin = httpx.URL(value)
    if (
        not origin.host or origin.userinfo or origin.query or origin.fragment or origin.path != "/"
        or (origin.scheme != "https" and (origin.scheme, origin.host) != ("http", "127.0.0.1"))
    ):
        raise ValueError("The LightNow gateway must be an HTTPS origin or a loopback HTTP origin.")
    return origin


def _end_to_end(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    hop_headers = HOP_HEADERS | {
        name.strip().lower()
        for key, value in headers if key.lower() == b"connection"
        for name in value.split(b",")
    }
    return [(key, value) for key, value in headers if key.lower() not in hop_headers]


def native_app(
    presence: ClientPresence, gateway: httpx.URL, capability: str, verify=True, *,
    target: str | None = None,
) -> Starlette:
    if target is not None and (
        presence.client is NativeClient.CODEX or not isinstance(target, str) or not TARGET_ID.fullmatch(target)
    ):
        raise ValueError("Invalid Claude Gateway target ID")
    prefix = f"/targets/{target}" if target is not None else ""
    codex = presence.client is NativeClient.CODEX
    local_header, local_value = (LOCAL_TOKEN_HEADER, capability) if codex else ("authorization", f"Bearer {capability}")
    @asynccontextmanager
    async def lifespan(app):
        try:
            await presence.renew()
            renewals = asyncio.create_task(presence.run())
            try:
                async with httpx.AsyncClient(
                    verify=verify, trust_env=False, follow_redirects=False, timeout=httpx.Timeout(30, read=None)
                ) as client:
                    app.state.upstream = client
                    yield
            finally:
                renewals.cancel()
                with suppress(asyncio.CancelledError):
                    await renewals
        finally:
            await presence.disconnect()

    async def forward(request: Request):
        candidates = request.headers.getlist(local_header)
        if len(candidates) != 1 or not secrets.compare_digest(candidates[0].encode(), local_value.encode()):
            return JSONResponse({"error": {"code": "local_client_unauthorized"}}, 401)
        if "upgrade" in request.headers:
            return JSONResponse({"error": {"code": "unsupported_transport"}}, 400)
        if request.method == "HEAD":
            return JSONResponse({"error": {"code": "unsupported_method"}}, 405)
        try:
            actor = await presence.registry.cli_authorization_headers()
        except Exception:
            return JSONResponse({"error": {"code": "lightnow_sign_in_required"}}, 401)

        private_headers = {b"x-tenant", b"x-original-url", b"x-rewrite-url"}
        if not codex:
            private_headers.update({b"authorization", b"x-api-key", b"anthropic-workspace-id"})
        headers = [
            (key, value) for key, value in _end_to_end(request.headers.raw)
            if key.lower() not in private_headers
            and not key.lower().startswith((b"x-lightnow-", b"x-forwarded-"))
        ]
        headers.append((b"x-lightnow-authorization" if codex else b"authorization", actor["Authorization"].encode("ascii")))
        if tenant := actor.get("X-Tenant"):
            headers.append((b"x-tenant", tenant.encode("ascii")))
        if binding := presence.active_binding():
            headers.append((CLIENT_BINDING_HEADER.encode("ascii"), binding.encode("ascii")))

        client = request.app.state.upstream
        path = prefix + request.url.path
        if codex and request.method == "POST" and path == CODEX_PREFIX + "/responses":
            path = FILTERED_CODEX_PREFIX + "/responses"
        url = gateway.copy_with(path=path, query=request.scope["query_string"] or None)
        upstream = client.build_request(request.method, url, headers=headers,
                                        content=request.stream() if request.method == "POST" else None)
        try:
            response = await client.send(upstream, stream=True)
        except httpx.RequestError:
            return JSONResponse({"error": {"code": "lightnow_gateway_unavailable"}}, 502)
        if response.has_redirect_location:
            await response.aclose()
            return JSONResponse({"error": {"code": "lightnow_gateway_redirect"}}, 502)

        async def response_body():
            try:
                async for chunk in response.aiter_raw():
                    yield chunk
            finally:
                await response.aclose()

        stream = StreamingResponse(response_body(), status_code=response.status_code,
                                   background=BackgroundTask(response.aclose))
        stream.raw_headers = [
            (key.lower(), value) for key, value in _end_to_end(response.headers.raw)
            if key.lower() != b"x-tenant"
            and (not key.lower().startswith(b"x-lightnow-") or key.lower() == b"x-lightnow-request-id")
        ]
        return stream

    routes = [
        Route(CODEX_PREFIX + "/models", forward, methods=["GET"]),
        Route(CODEX_PREFIX + "/responses", forward, methods=["POST"]),
        Route(CODEX_PREFIX + "/responses/compact", forward, methods=["POST"]),
    ] if codex else [Route("/v1/messages", forward, methods=["POST"])]
    app = Starlette(lifespan=lifespan, routes=routes)
    app.router.redirect_slashes = False
    return app


class _LoopbackServer(uvicorn.Server):
    def capture_signals(self):
        # The foreground launcher owns cancellation and waits for disconnect.
        return nullcontext()


def _codex_overrides(endpoint: str) -> list[str]:
    return [
        "-c", CODEX_COMPACT_CONFIG,
        "-c", 'model_provider="lightnow_managed_ai"',
        "-c", "model_providers.lightnow_managed_ai={name=\"LightNow Gateway\", "
        f"base_url={json.dumps(endpoint)}, wire_api=\"responses\", requires_openai_auth=true, "
        f"{', '.join(CODEX_RETRY_LIMITS)}, "
        f"supports_websockets=false, env_http_headers={{{json.dumps(LOCAL_TOKEN_HEADER)}={json.dumps(LOCAL_TOKEN_VAR)}}}}}",
    ]


async def run_native(
    presence: ClientPresence, gateway: httpx.URL, executable: str, args: list[str],
    verify=True, *, target: str | None = None, port: int = 0,
) -> int:
    capability = secrets.token_urlsafe(32)
    app = native_app(presence, gateway, capability, verify, target=target)
    config = uvicorn.Config(app, access_log=False, proxy_headers=False, ws="none", log_config=None,
                            timeout_graceful_shutdown=3)
    server = _LoopbackServer(config)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
        env = os.environ.copy()
        env.pop(DESKTOP_TOKEN_VAR, None)
        overrides = []
        if presence.client is NativeClient.CODEX:
            overrides = _codex_overrides(endpoint + CODEX_PREFIX)
            env[LOCAL_TOKEN_VAR] = capability
        else:
            env.pop("ANTHROPIC_API_KEY", None)
            env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
            no_proxy = ",".join(filter(None, ("127.0.0.1", env.get("NO_PROXY"), env.get("no_proxy"))))
            env.update(NO_PROXY=no_proxy, no_proxy=no_proxy)
            if presence.client is NativeClient.CLAUDE_DESKTOP:
                env.pop("ANTHROPIC_BASE_URL", None)
                env.pop("ANTHROPIC_AUTH_TOKEN", None)
                env[DESKTOP_TOKEN_VAR] = capability
            else:
                env.update(ANTHROPIC_BASE_URL=endpoint, ANTHROPIC_AUTH_TOKEN=capability,
                           CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        child = None
        try:
            async with asyncio.timeout(8):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("LightNow loopback server could not start")
                    await asyncio.sleep(0.01)
            child = await asyncio.create_subprocess_exec(
                executable, *overrides, *args, env=env
            )
            return await child.wait()
        finally:
            try:
                if child is not None and child.returncode is None:
                    with suppress(ProcessLookupError):
                        child.terminate()
                    try:
                        await asyncio.wait_for(child.wait(), timeout=3)
                    except TimeoutError:
                        with suppress(ProcessLookupError):
                            child.kill()
                        await child.wait()
            finally:
                server.should_exit = True
                await serving
