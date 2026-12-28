"""Launch native AI clients with the selected LightNow CLI account and workspace."""

import asyncio
import os
import plistlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
from pathlib import Path
from uuid import UUID
from xml.parsers.expat import ExpatError

import httpx
import typer
from pydantic import HttpUrl

from lightnow_gateway.native_client import (
    CLAUDE_ALTERNATE_PROVIDER_FLAGS,
    DESKTOP_TOKEN_VAR,
    ClientPresence,
    NativeClient,
    gateway_origin,
    run_native,
)
from lightnow_gateway.transport_contract import TARGET_ID
from lightnow_proxy.config import RegistryApiConfig
from lightnow_proxy.registry import CliSession, RegistryApiClient, RegistryApiError

from ..config import config_manager
from .integrations import discover_local_lightnow_ca_file, runtime_device_platform

DESKTOP_CREDENTIAL_COMMAND = "_claude-desktop-credential"


def codex(
    ctx: typer.Context,
    gateway: str = typer.Option(..., help="Origin of the LightNow AI Gateway."),
) -> None:
    """Use the LightNow AI Gateway with an existing Codex ChatGPT sign-in."""
    _launch(ctx, gateway, NativeClient.CODEX, "codex")


def claude(
    ctx: typer.Context,
    gateway: str = typer.Option(..., help="Origin of the LightNow AI Gateway."),
    target: str | None = typer.Option(
        None, help="Reviewed Gateway target ID (optional)."
    ),
) -> None:
    """Use Claude Code with the selected LightNow CLI account and workspace."""
    if any(
        os.getenv(name, "").lower() in {"1", "true", "yes", "on"}
        for name in CLAUDE_ALTERNATE_PROVIDER_FLAGS
    ):
        typer.echo(
            "This Claude Code environment selects an alternate provider. Use the Anthropic Messages gateway mode.",
            err=True,
        )
        raise typer.Exit(2)
    _launch(ctx, gateway, NativeClient.CLAUDE, "claude", target)


def claude_desktop(
    ctx: typer.Context,
    gateway: str = typer.Option(..., help="Origin of the LightNow AI Gateway."),
    port: int = typer.Option(
        ..., min=1024, max=65535, help="Port from the managed Claude 3P gateway URL."
    ),
    target: str | None = typer.Option(
        None, help="Reviewed Gateway target ID (optional)."
    ),
) -> None:
    """Start Claude Desktop on Linux or macOS with prepared 3P gateway settings."""
    binary = "claude-desktop"
    if sys.platform == "darwin":
        try:
            binary = _macos_desktop_executable(
                (
                    Path("/Applications/Claude.app"),
                    Path.home() / "Applications/Claude.app",
                )
            )
        except ValueError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(2) from None
    elif sys.platform != "linux":
        typer.echo(
            "This launcher supports Claude Desktop on Linux and macOS.", err=True
        )
        raise typer.Exit(2)
    _launch(ctx, gateway, NativeClient.CLAUDE_DESKTOP, binary, target, port)


def _macos_desktop_executable(apps: tuple[Path, ...]) -> str:
    executables = []
    invalid_bundle = (
        "Claude Desktop is missing or its macOS app bundle is invalid. "
        "Install Claude Desktop in /Applications or ~/Applications."
    )
    try:
        for app in apps:
            if not app.exists():
                continue
            contents = app.resolve(strict=True) / "Contents"
            with (contents / "Info.plist").open("rb") as stream:
                info = plistlib.load(stream)
            if not isinstance(info, dict):
                raise ValueError(invalid_bundle)
            name = info.get("CFBundleExecutable")
            if (
                info.get("CFBundleIdentifier") != "com.anthropic.claudefordesktop"
                or not isinstance(name, str)
                or name in {"", ".", ".."}
                or Path(name).name != name
            ):
                raise ValueError(invalid_bundle)
            executable = (contents / "MacOS" / name).resolve(strict=True)
            if (
                executable.parent != contents / "MacOS"
                or not executable.is_file()
                or not os.access(executable, os.X_OK)
            ):
                raise ValueError(invalid_bundle)
            executables.append(str(executable))
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
        raise ValueError(invalid_bundle) from None
    if not executables:
        raise ValueError(invalid_bundle)

    process_error = "LightNow could not check whether Claude Desktop is running."
    try:
        # comm contains executable paths, never process arguments or environment.
        inventory = subprocess.run(
            ["/bin/ps", "-ww", "-axo", "uid=,comm="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ValueError(process_error) from None
    if inventory.returncode != 0 or not inventory.stdout.strip():
        raise ValueError(process_error)
    for row in inventory.stdout.splitlines():
        fields = row.split(maxsplit=1)
        if len(fields) != 2:
            raise ValueError(process_error)
        try:
            uid = int(fields[0])
        except ValueError:
            raise ValueError(process_error) from None
        if uid == os.getuid() and fields[1] in executables:
            raise ValueError(
                "Quit Claude Desktop before starting it with LightNow. "
                "The running app cannot use this session's local helper credential."
            )
    return executables[0]


def desktop_credential() -> None:
    """Return the process-local credential to the Claude Desktop helper pipe."""
    capability = os.getenv(DESKTOP_TOKEN_VAR, "")
    if sys.stdout.isatty() or re.fullmatch(r"[A-Za-z0-9_-]{43}", capability) is None:
        raise typer.Exit(1)
    typer.echo(capability)


def _launch(
    ctx: typer.Context,
    gateway: str,
    client: NativeClient,
    binary: str,
    target: str | None = None,
    port: int = 0,
) -> None:
    if target is not None and not TARGET_ID.fullmatch(target):
        typer.echo("Supply a valid Gateway target ID.", err=True)
        raise typer.Exit(2)
    try:
        origin = gateway_origin(gateway)
    except (ValueError, httpx.InvalidURL):
        typer.echo("Supply the HTTPS origin of the LightNow gateway.", err=True)
        raise typer.Exit(2) from None

    # Never hand bearer credentials or user arguments to a Windows batch shim.
    executable = shutil.which(binary + ".exe" if os.name == "nt" else binary)
    if os.name == "nt" and executable and not executable.lower().endswith(".exe"):
        executable = None
    if not executable:
        required = binary + ".exe" if os.name == "nt" else binary
        typer.echo(f"The {required} CLI is required on PATH.", err=True)
        raise typer.Exit(2)

    active = config_manager.load_config()
    if not active.active_session_id or not active.issuer or not active.registry_api_url:
        typer.echo("Sign in using `lightnow login` first.", err=True)
        raise typer.Exit(1)

    path = config_manager.sessions_dir / f"{active.active_session_id}.json"
    try:
        session = CliSession.load(path)
        if (
            not session.subject
            or session.session_id != active.active_session_id
            or session.raw.get("registry_api_url") != active.registry_api_url
            or session.issuer != active.issuer
            or session.client_id != active.client_id
            or session.tenant_id is not None
        ):
            raise ValueError("Invalid named session")
        ca = discover_local_lightnow_ca_file(active.registry_api_url)
        registry = RegistryApiClient(
            RegistryApiConfig(
                base_url=HttpUrl(active.registry_api_url),
                use_cli_session=True,
                cli_session_path=str(path),
                expected_issuer=active.issuer,
                expected_subject=session.subject,
                cli_tenant_id=active.selected_tenant,
                ca_file=str(ca) if ca else None,
                include_secrets=False,
            )
        )
        installation = UUID(config_manager.get_or_create_device_installation_id())
    except (OSError, RegistryApiError, ValueError):
        typer.echo(
            "LightNow could not open the selected session. Sign in again.", err=True
        )
        raise typer.Exit(1) from None

    presence = ClientPresence(
        registry, installation, runtime_device_platform(), socket.gethostname(), client
    )
    try:
        gateway_ca = discover_local_lightnow_ca_file(str(origin))
        verify = (
            ssl.create_default_context(cafile=str(gateway_ca)) if gateway_ca else True
        )
        status = asyncio.run(
            run_native(
                presence,
                origin,
                executable,
                ctx.args,
                verify,
                target=target,
                port=port,
            )
        )
    except (OSError, RuntimeError, TimeoutError):
        typer.echo("LightNow could not start the AI gateway connection.", err=True)
        raise typer.Exit(1) from None
    raise typer.Exit(status if status >= 0 else 128 - status)
