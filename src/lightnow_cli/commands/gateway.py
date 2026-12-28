"""User-facing navigation for the existing Gateway commands and identities."""

import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypeGuard
from urllib.parse import urlsplit

import httpx
import typer
from rich import box
from rich.console import Console
from rich.prompt import IntPrompt
from rich.table import Table
from rich.text import Text

from lightnow_proxy.registry import CliSession, RegistryApiError

from ..browser_setup import (
    BROWSER_LABELS,
    FIREFOX_EXISTING_PROFILE_STATE,
    private_directory,
)
from ..config import config_manager
from ..console import command_hints
from ..firefox_agent import browser_agent_status
from ..native_setup import NativeSetupError, SetupClient, private_object
from . import gateway_helper

PROFILE_PATTERN = r"(firefox|chrome|macos-proxy|windows-proxy)-[a-f0-9]{32}"
console = Console()
err_console = Console(stderr=True)


@dataclass(frozen=True)
class ProfileSummary:
    """Display metadata from the existing receipt; never an authority input."""

    client: SetupClient
    account: str
    gateway: str
    connection: str
    workspace: str | None = None


app = typer.Typer(
    help="Manage AI Gateway connections on this computer.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    epilog=(
        "[bold]Start here[/bold]\n\n"
        "[bold cyan]lightnow gateway profiles[/bold cyan] — show saved connections.\n\n"
        "[bold cyan]lightnow gateway open[/bold cyan] — open a browser connection.\n\n"
        "[bold cyan]lightnow gateway start[/bold cyan] — start a proxy login item."
    ),
)

app.add_typer(gateway_helper.app, name="helper")


def _display(value: str) -> str:
    return "".join(c for c in value if c.isprintable())[:160]


def _profile_labels(session: CliSession, tenant: str) -> tuple[str, str | None]:
    """Use only the bound session for display, even when the CLI changes accounts."""
    claims = session.token_claims()
    if claims.get("iss") != session.issuer or claims.get("sub") != session.subject:
        return "account binding mismatch", None

    def readable(value: object) -> TypeGuard[str]:
        return (
            isinstance(value, str)
            and bool(value.strip())
            and value not in (tenant, session.subject, session.session_id)
            and not re.search(
                r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", value, re.I
            )
        )

    account = next(
        (
            label
            for label in (
                claims.get("email"),
                session.account_label,
                claims.get("preferred_username"),
            )
            if readable(label)
        ),
        "saved account",
    )
    organizations = claims.get("organization")
    aliases = (
        [
            alias
            for alias, membership in organizations.items()
            if isinstance(membership, dict)
            and membership.get("id") == tenant
            and readable(alias)
        ]
        if isinstance(organizations, dict)
        else []
    )
    return account, _display(aliases[0]) if len(aliases) == 1 else None


def local_profiles(*, agents_only: bool = False) -> dict[str, ProfileSummary]:
    """Read existing ownership metadata; never guess from the active CLI account."""
    root = config_manager.config_dir / "browser-profiles"
    profiles: dict[str, ProfileSummary] = {}
    if os.path.lexists(root):
        private_directory(config_manager.config_dir)
        private_directory(root)
        for directory in sorted(root.iterdir()):
            match = re.fullmatch(PROFILE_PATTERN, directory.name)
            if match is None or (
                agents_only and match[1] in {"chrome", "windows-proxy"}
            ):
                continue
            private_directory(directory)
            receipt, _ = private_object(directory / "lightnow-ai.json")
            binding = receipt.get("binding")
            if (
                not isinstance(binding, dict)
                or binding.get("client") != match[1]
                or not all(
                    isinstance(binding.get(key), str) and binding[key]
                    for key in (
                        "issuer",
                        "subject",
                        "tenant_identifier",
                        "gateway_origin",
                    )
                )
            ):
                raise NativeSetupError("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
            client = SetupClient(match[1])
            workspace = None
            account = "signed-out account"
            session_id = binding.get("session_id")
            if isinstance(session_id, str) and re.fullmatch(
                r"[a-f0-9]{24}", session_id
            ):
                session_path = config_manager.sessions_dir / f"{session_id}.json"
                if os.path.lexists(session_path):
                    private_directory(config_manager.sessions_dir)
                    private_object(session_path)
                    account = "account binding mismatch"
                    try:
                        session = CliSession.load(session_path)
                        if (
                            session.session_id == session_id
                            and session.issuer == binding["issuer"]
                            and session.subject == binding["subject"]
                        ):
                            account, workspace = _profile_labels(
                                session, binding["tenant_identifier"]
                            )
                    except RegistryApiError:
                        account = "login metadata unavailable"
            destination = (
                urlsplit(binding["gateway_origin"]).hostname or "unknown gateway"
            )
            profiles[directory.name] = ProfileSummary(
                client=client,
                account=_display(account),
                workspace=workspace,
                gateway=_display(destination),
                connection=(
                    "System proxy"
                    if client.is_device_proxy
                    else (
                        "Existing browser"
                        if receipt.get("state") == FIREFOX_EXISTING_PROFILE_STATE
                        else "Dedicated browser"
                    )
                ),
            )
    # A user must also be able to stop an orphaned item after logout, expiry or
    # profile removal. The existing owner validates its complete plist on removal.
    agents = Path.home() / "Library" / "LaunchAgents"
    if sys.platform == "darwin" and agents.exists():
        for path in sorted(agents.glob("ai.lightnow.gateway.*.plist")):
            profile = path.name.removeprefix("ai.lightnow.gateway.").removesuffix(
                ".plist"
            )
            match = re.fullmatch(PROFILE_PATTERN, profile)
            if match and match[1] != "chrome" and profile not in profiles:
                profiles[profile] = ProfileSummary(
                    client=SetupClient(match[1]),
                    account="Saved login item",
                    gateway="",
                    connection="Saved login item",
                )
    return profiles


def _show_profiles(
    found: dict[str, ProfileSummary],
    *,
    title: str,
    output: Console,
    details: bool = False,
    numbered: bool = False,
    states: dict[str, str] | None = None,
) -> None:
    if details:
        output.print(title, style="bold")
        for profile in found.values():
            output.print()
            heading = Text(BROWSER_LABELS[profile.client], style="bold")
            heading.append(" · " + profile.account, style="none")
            output.print(heading)
            fields = Table.grid(padding=(0, 2))
            fields.add_column(style="dim")
            fields.add_column(overflow="fold")
            fields.add_row("Workspace", Text(profile.workspace or "Unavailable"))
            fields.add_row("Gateway", Text(profile.gateway or "Not available"))
            fields.add_row("Connection", Text(profile.connection))
            output.print(fields)
        return
    table = Table(
        title=title,
        title_style="bold",
        title_justify="left",
        box=box.SIMPLE_HEAD,
        padding=(0, 1),
        show_edge=False,
    )
    if numbered:
        table.add_column("#", justify="right")
    table.add_column("Client", style="bold")
    table.add_column("Account", overflow="fold")
    show_workspace = any(p.workspace for p in found.values())
    if show_workspace:
        table.add_column("Workspace", overflow="fold")
    show_gateway = len({p.gateway for p in found.values()}) > 1
    if show_gateway:
        table.add_column("Gateway", overflow="fold")
    if states is not None:
        table.add_column("Login item")
    for index, (key, profile) in enumerate(found.items(), 1):
        values = ([str(index)] if numbered else []) + [
            BROWSER_LABELS[profile.client],
            profile.account,
        ]
        if show_workspace:
            values.append(profile.workspace or "Unavailable")
        if show_gateway:
            values.append(profile.gateway or "Not available")
        if states is not None:
            values.append(states[key])
        table.add_row(*(Text(value) for value in values))
    output.print(table)


def select_profile(
    profile: str | None, client: SetupClient | None = None, *, agents_only: bool = False
) -> str:
    """Select one exact identity, or ask instead of choosing between accounts."""
    if client is not None and not client.is_browser:
        raise typer.BadParameter(
            "Choose chrome, firefox, macos-proxy or windows-proxy for browser connections.",
            param_hint="--client",
        )
    if agents_only and (
        client == SetupClient.WINDOWS_PROXY
        or (profile or "").startswith("windows-proxy-")
    ):
        raise typer.BadParameter(
            "Use 'lightnow gateway open --client windows-proxy' in the foreground."
        )
    if agents_only and client == SetupClient.CHROME:
        raise typer.BadParameter(
            "Chrome opens with 'lightnow gateway open --client chrome'.",
            param_hint="--client",
        )
    if profile is not None:
        match = re.fullmatch(PROFILE_PATTERN, profile)
        if match is None:
            raise typer.BadParameter(
                "Omit this internal selector and choose a saved connection.",
                param_hint="--profile",
            )
        if client is not None and match[1] != client:
            raise typer.BadParameter(
                "The profile belongs to a different client.", param_hint="--client"
            )
        if agents_only and match[1] in {"chrome", "windows-proxy"}:
            raise typer.BadParameter(
                "Chrome opens with 'lightnow gateway open --client chrome'."
            )
        return profile
    try:
        profiles = local_profiles(agents_only=agents_only)
    except (NativeSetupError, OSError, ValueError):
        typer.echo(
            "Cannot read the saved Gateway profiles safely. Check their ownership and permissions.",
            err=True,
        )
        raise typer.Exit(1) from None
    if client is not None:
        profiles = {
            key: label
            for key, label in profiles.items()
            if key.startswith(f"{client}-")
        }
    if not profiles:
        typer.echo(
            "No matching Gateway connection is configured. Run 'lightnow gateway clients' "
            "to see supported clients, then use 'lightnow gateway configure --help' for setup.",
            err=True,
        )
        raise typer.Exit(1)
    choices = list(profiles)
    if len(choices) == 1:
        selected = choices[0]
    else:
        _show_profiles(
            profiles, title="Choose a connection", output=err_console, numbered=True
        )
        # Only the columns visible in the picker can disambiguate a choice.
        rows = [
            (
                p.client,
                p.account,
                p.workspace or "Unavailable",
                p.gateway or "Not available",
            )
            for p in profiles.values()
        ]
        counts = Counter(rows)
        unique = [str(n) for n, row in enumerate(rows, 1) if counts[row] == 1]
        if len(unique) != len(choices):
            typer.echo(
                "Connections with identical display information cannot be selected safely.",
                err=True,
            )
            if not unique:
                raise typer.Exit(2)
        if not sys.stdin.isatty():
            typer.echo(
                "More than one connection matches. Use --client to narrow the selection, "
                "or choose a connection in an interactive terminal.",
                err=True,
            )
            raise typer.Exit(2)
        selected_index = IntPrompt.ask(
            "Choose a connection",
            choices=unique,
            console=err_console,
        )
        selected = choices[selected_index - 1]
    picked = profiles[selected]
    err_console.print(Text(f"Using {BROWSER_LABELS[picked.client]} · {picked.account}"))
    return selected


@app.command("profiles")
def profiles(
    details: bool = typer.Option(
        False, help="Show Gateway destinations and browser connection modes."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output connection information as JSON."
    ),
) -> None:
    """Show saved browser connections; no sign-in needed."""
    try:
        found = local_profiles()
    except (NativeSetupError, OSError, ValueError):
        typer.echo(
            "Cannot read the saved Gateway profiles safely. Check their ownership and permissions.",
            err=True,
        )
        raise typer.Exit(1) from None
    if json_output:
        typer.echo(json.dumps([asdict(value) for value in found.values()], indent=2))
        return
    if not found:
        typer.echo(
            "No browser connections configured. Start with 'lightnow gateway clients'."
        )
        return
    _show_profiles(found, title="Gateway connections", output=console, details=details)
    command_hints(
        err_console,
        ("lightnow gateway open", "Open a browser connection"),
        ("lightnow gateway start", "Start a proxy login item"),
    )


@app.command("status")
def status() -> None:
    """Check local proxy login items without contacting the hosted Gateway."""
    try:
        found = local_profiles(agents_only=True)
        if not found:
            typer.echo(
                "No proxy login items configured. See 'lightnow gateway profiles'."
            )
        if found:
            states = {key: browser_agent_status(key) for key in found}
            _show_profiles(
                found, title="Proxy login items", output=console, states=states
            )
    except (NativeSetupError, OSError, ValueError):
        typer.echo(
            "Cannot verify a Gateway login item. Check launchd access and the item's ownership.",
            err=True,
        )
        raise typer.Exit(1) from None
    if found:
        err_console.print(
            "Signing in to the CLI does not switch a saved proxy account."
        )
        command_hints(
            err_console, ("lightnow status", "Compare the current CLI account")
        )
    if found and any(state == "registered" for state in states.values()):
        err_console.print("Registration does not verify Gateway health.")


@app.command("start")
def start(
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
    client: SetupClient | None = typer.Option(
        None, help="Limit selection to firefox or macos-proxy."
    ),
    expires_at: str | None = typer.Option(
        None, help="Future ISO-8601 expiry for Firefox; macOS renews automatically."
    ),
    listen_port: int | None = typer.Option(
        None, min=1024, max=65535, help="Local proxy port."
    ),
    claude_web: bool = typer.Option(
        False, help="Include Claude Web if you have configured the preview."
    ),
    chatgpt_web: bool = typer.Option(
        True, help="Include ChatGPT Web in the shared proxy's destination selection."
    ),
    network_service: str | None = typer.Option(
        None,
        help="Activate the macOS proxy for this network service and save its previous PAC settings.",
    ),
) -> None:
    """Start a proxy; optionally activate routing for a named macOS network service."""
    from ..macos_network_proxy import lifecycle_operation
    from .ai_gateway_config import browser_agent

    def install() -> None:
        browser_agent(
            profile=profile,
            expires_at=expires_at,
            listen_port=listen_port,
            remove=False,
            claude_web=claude_web,
            chatgpt_web=chatgpt_web,
            client=client,
        )

    try:
        with lifecycle_operation():
            if network_service is None:
                install()
                return
            from lightnow_gateway.browser_transport import (
                BROWSER_HOST,
                CLAUDE_WEB_HOST,
                browser_pac,
            )

            from ..macos_network_proxy import start_network_proxy

            profile = select_profile(profile, client, agents_only=True)
            port = listen_port or 9156
            hosts = ((BROWSER_HOST,) if chatgpt_web else ()) + (
                (CLAUDE_WEB_HOST,) if claude_web else ()
            )
            start_network_proxy(
                profile, network_service, port, browser_pac(port, hosts=hosts), install
            )
    except (
        NativeSetupError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
        httpx.HTTPError,
    ) as error:
        _network_proxy_error(error)
    typer.echo(
        "Gateway routing activated. Its previous network proxy settings are saved for 'lightnow gateway stop'."
    )


@app.command("stop")
def stop(
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
    client: SetupClient | None = typer.Option(
        None, help="Limit selection to firefox or macos-proxy."
    ),
) -> None:
    """Restore CLI-managed network routing, then remove the proxy login item."""
    from ..macos_network_proxy import lifecycle_operation, restore_network_proxy
    from .ai_gateway_config import browser_agent

    selected = select_profile(profile, client, agents_only=True)
    try:
        with lifecycle_operation():
            if selected.startswith("macos-proxy-") and sys.platform == "darwin":
                if restore_network_proxy(selected):
                    typer.echo(
                        "Restored the network service's previous proxy settings."
                    )
                _check_system_proxy_restored()
            browser_agent(
                profile=selected,
                expires_at=None,
                listen_port=None,
                remove=True,
                claude_web=False,
                chatgpt_web=True,
                client=client,
            )
    except (NativeSetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        _network_proxy_error(error)


def _network_proxy_error(error: Exception) -> None:
    code = (
        str(error)
        if isinstance(error, NativeSetupError)
        else "MACOS_PROXY_NETWORK_UNAVAILABLE"
    )
    typer.echo(f"Cannot change Gateway network routing ({code}).", err=True)
    if code == "MACOS_PROXY_LIFECYCLE_BUSY":
        typer.echo(
            "Another Gateway setup, start or stop is running. Wait for it to finish and retry.",
            err=True,
        )
        raise typer.Exit(1) from None
    if code.startswith("MACOS_PROXY_HELPER_"):
        typer.echo(
            "Run 'lightnow gateway helper status' to check the one-time macOS setup.",
            err=True,
        )
    if code in {
        "MACOS_PROXY_HELPER_NOT_READY",
        "MACOS_PROXY_HELPER_APPROVAL_REQUIRED",
        "MACOS_PROXY_HELPER_NOT_INSTALLED",
    }:
        raise typer.Exit(1) from None
    typer.echo(
        "The proxy login item may still be running. Use 'lightnow gateway stop' to restore CLI-managed routing. "
        "Changes made outside the CLI are preserved; resolve a reported state conflict before stopping the listener.",
        err=True,
    )
    raise typer.Exit(1) from None


def _check_system_proxy_restored() -> None:
    # Existing setup never captured the prior OS settings. Do not invent a
    # replacement or stop the listener while a network service still routes to it.
    def networksetup(*arguments: str) -> str:
        result = subprocess.run(
            ["/usr/sbin/networksetup", *arguments],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
            env={**os.environ, "LC_ALL": "C"},
        )
        return result.stdout

    try:
        services = networksetup("-listallnetworkservices").splitlines()
        if not services or "asterisk" not in services[0].lower():
            raise ValueError("Unexpected network service listing")
        for service in services[1:]:
            settings = networksetup("-getautoproxyurl", service.removeprefix("*"))
            values = dict(
                line.split(": ", 1) for line in settings.splitlines() if ": " in line
            )
            if values.get("Enabled") not in {"Yes", "No"} or "URL" not in values:
                raise ValueError("Unexpected network proxy state")
            if values["Enabled"] == "Yes" and re.fullmatch(
                r"http://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]+/lightnow-browser\.pac",
                values["URL"],
            ):
                typer.echo(
                    f"The network service '{_display(service.removeprefix('*'))}' still uses LightNow. "
                    "Open System Settings > Network > this service > Details > Proxies. "
                    "Restore its previous Automatic Proxy Configuration, then repeat 'lightnow gateway stop'. "
                    "The login item was not changed.",
                    err=True,
                )
                raise typer.Exit(1)
    except (OSError, ValueError, subprocess.SubprocessError):
        typer.echo(
            "Cannot verify macOS proxy settings. Restore the previous proxy settings in System Settings "
            "before removing the login item with 'lightnow ai-gateway-browser-agent --remove'.",
            err=True,
        )
        raise typer.Exit(1) from None
