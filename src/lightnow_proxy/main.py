from __future__ import annotations

from enum import Enum
from typing import Annotated

import typer
import anyio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import signal

from mcp.server.stdio import stdio_server
import uvicorn

from lightnow_proxy.app import LocalProxyMCPApp, create_app
from lightnow_proxy.capture import (
    capture_enabled,
    capture_read_stream,
    initialize_capture_file,
    initialize_client_context,
)
from lightnow_proxy.config import ProxyConfig, load_config
from lightnow_proxy.health import build_health_report, format_health_summary, health_exit_code
from lightnow_proxy.mcp_content import initialize_inspection
from lightnow_proxy.router import ToolRouter

DEFAULT_CONFIG_PATH = Path.home() / ".lightnow" / "lightnow-proxy" / "default.yaml"


app = typer.Typer(help="Run or check the local MCP proxy.", no_args_is_help=True)


class Transport(str, Enum):
    http = "http"
    stdio = "stdio"


@app.callback()
def proxy() -> None:
    """Manage the local MCP proxy."""


@app.command()
def run(
    config_path: Annotated[
        str | None, typer.Option("--config", envvar="LIGHTNOW_PROXY_CONFIG", help="Path to the proxy YAML file.")
    ] = None,
    transport: Annotated[
        Transport, typer.Option("--transport", envvar=["LIGHTNOW_PROXY_TRANSPORT", "MCP_PROXY_TRANSPORT"])
    ] = Transport.http,
    capture_path: Annotated[
        str | None, typer.Option("--capture-path", envvar=["LIGHTNOW_PROXY_CAPTURE_PATH", "MCP_PROXY_CAPTURE_PATH"],
                                 help="Optional path for redacted MCP request capture.")
    ] = None,
    warm_tools_cache: Annotated[bool, typer.Option("--warm-tools-cache", help="Refresh the tool list and exit.")] = False,
    health: Annotated[bool, typer.Option("--health", help="Check the configured profile and upstreams, then exit.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print health results as JSON.")] = False,
    secret_store_worker: Annotated[
        bool, typer.Option("--secret-store-worker", help="Run the outbound Secret Store worker without a listener.")
    ] = False,
) -> None:
    """Start the MCP proxy over HTTP or stdio."""
    if config_path is None:
        config_path = str(DEFAULT_CONFIG_PATH)
    try:
        config = load_config(config_path)
    except FileNotFoundError:
        raise typer.BadParameter(
            f"config file not found: {config_path} "
            "(run `lightnow sync --client <client> --local-proxy` first, "
            "or set --config/LIGHTNOW_PROXY_CONFIG)"
        )
    if secret_store_worker:
        if not config.runtime_secrets.worker_enabled or not config.runtime_secrets.connector_id:
            raise typer.BadParameter("--secret-store-worker requires an enabled organization connector worker")
        anyio.run(run_secret_store_worker, config)
        return
    if config.runtime_secrets.worker_enabled and config.runtime_secrets.connector_id:
        raise typer.BadParameter("Organization connectors require --secret-store-worker")
    if health:
        report = anyio.run(build_and_emit_health_report, config)
        if as_json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print(format_health_summary(report))
        raise SystemExit(health_exit_code(report))
    if warm_tools_cache:
        anyio.run(warm_tools_cache, config)
        return
    if transport == Transport.stdio:
        anyio.run(run_stdio, config, capture_path, config_path, os.name == "posix")
        return

    app = create_app(config)
    uvicorn.run(app, host=config.server.host, port=config.server.port)


async def run_secret_store_worker(config: ProxyConfig) -> None:
    router = ToolRouter(config)
    if router._secret_worker is None:
        raise RuntimeError("Secret Store worker is not configured")
    await router._secret_worker.run_connector()


async def build_and_emit_health_report(config: ProxyConfig) -> dict:
    router = ToolRouter(config)
    try:
        report = await build_health_report(config, router=router)
        await router.emit_health_event(report)
        return report
    finally:
        await router.close_runtime_events()


async def warm_tools_cache(config: ProxyConfig) -> None:
    if not config.local_proxy.enabled:
        raise RuntimeError("tools cache warming requires local_proxy.enabled=true")
    router = ToolRouter(config)
    try:
        tools = await router.list_tools(config.local_proxy.profile)
        print(f"Warmed tools cache for profile {config.local_proxy.profile}: {len(tools)} tools")
    finally:
        await router.close_runtime_events()


async def run_stdio(
    config: ProxyConfig, capture_path: str | None = None, config_path: str = "", handle_sigterm: bool = False
) -> None:
    if not config.local_proxy.enabled:
        raise RuntimeError("stdio transport requires local_proxy.enabled=true")

    router = ToolRouter(config)
    server = LocalProxyMCPApp(config, router).server
    if router.registry_client is not None and router.registry_client.content_inspection_enabled:
        initialize_inspection()
    terminating = False

    async def receive_termination(signals, cancel_scope: anyio.CancelScope) -> None:
        nonlocal terminating
        async for _ in signals:
            terminating = True
            cancel_scope.cancel()
            return

    def observe_client_context(session_message) -> None:
        context = initialize_client_context(session_message)
        if context is not None:
            router.update_client_context(
                name=context.get("name"),
                version=context.get("version"),
                capability_keys=context.get("capability_keys"),
            )

    async with stdio_server() as (read_stream, write_stream):
        active_capture_path = capture_path if capture_enabled(capture_path) else None
        if active_capture_path is not None:
            initialize_capture_file(active_capture_path, config_path)
        captured_read_stream, forward_messages = await capture_read_stream(
            read_stream,
            active_capture_path,
            observe_client_context,
        )
        try:
            with anyio.open_signal_receiver(signal.SIGTERM) if handle_sigterm else nullcontext() as signals:
                try:
                    async with anyio.create_task_group() as task_group:
                        if signals is not None:
                            task_group.start_soon(receive_termination, signals, task_group.cancel_scope)
                        task_group.start_soon(forward_messages)
                        if router.device_heartbeat_enabled():
                            task_group.start_soon(router.run_device_heartbeat_loop)
                        if router.managed_events_enabled():
                            task_group.start_soon(router.run_managed_event_loop, True)
                        try:
                            await router.emit_lifecycle_event("runner_started")
                            await server.run(captured_read_stream, write_stream, server.create_initialization_options())
                        finally:
                            task_group.cancel_scope.cancel()
                finally:
                    # Join the heartbeat and uploader before releasing presence
                    # and draining the final audit events.
                    with anyio.CancelScope(shield=True):
                        try:
                            await router.close_device_presence()
                        finally:
                            try:
                                await router.close_managed_events()
                                await router.emit_lifecycle_event("runner_stopped")
                            finally:
                                await router.close_runtime_events()
        finally:
            if terminating:
                # Preserve normal signal exit even if the peer keeps stdin open.
                # The product shutdown above has already completed.
                signal.raise_signal(signal.SIGTERM)
