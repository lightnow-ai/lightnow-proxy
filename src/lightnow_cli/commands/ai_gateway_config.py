"""Configure native clients and prepare installed browser profiles."""

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional
from uuid import UUID

import httpx
import typer
from pydantic import HttpUrl

from lightnow_gateway.transport_contract import CLAUDE_WEB_HOST
from lightnow_proxy.config import RegistryApiConfig
from lightnow_proxy.registry import CliSession, RegistryApiClient, RegistryApiError

from ..browser_setup import (
    BROWSER_LABELS,
    FIREFOX_EXISTING_PROFILE_STATE,
    BrowserSetup,
    installed_browsers,
    private_directory,
)
from ..browser_trust import FirefoxTrust, ServerTrust, device_trust
from ..chrome_gateway import launch_chrome, open_chrome_trust
from ..config import config_manager
from ..console import command_hints
from ..firefox_agent import change_firefox_agent
from ..firefox_gateway import launch_firefox, serve_firefox
from ..macos_gateway import serve_macos_proxy
from ..native_setup import NativeSetup, NativeSetupError, SetupClient, private_object
from .gateway import err_console, select_profile
from .integrations import discover_local_lightnow_ca_file


def _failure_hint(code: str) -> None:
    hints = {
        "EXPLICIT_FUTURE_EXPIRY_REQUIRED": "Firefox needs a future expiry, for example --expires-at 2026-12-31T18:00:00Z.",
        "MACOS_PROXY_RENEWS_AUTOMATICALLY": "Omit --expires-at for the device proxy. It renews automatically.",
        "MACOS_PROXY_NETWORK_RESTORE_REQUIRED": (
            "Gateway network routing is active. Run 'lightnow gateway stop' before changing the proxy listener."
        ),
        "FIREFOX_AGENT_REMOVE_WITH_EXPIRY": "To remove the login item, omit --expires-at.",
        "FIREFOX_AGENT_REQUIRES_INSTALLED_CLI": (
            "Run uv tool install lightnow-proxy, "
            "then run uv tool update-shell and open a new terminal."
        ),
        "FIREFOX_AGENT_REQUIRES_EXISTING_PROFILE": (
            "This Firefox connection uses a dedicated browser profile. "
            "Open it with 'lightnow gateway open --client firefox'."
        ),
        "FIREFOX_AGENT_REQUIRES_MACOS_USER": "Run this command as your normal macOS user, without sudo.",
        "FIREFOX_AGENT_START_FAILED": (
            "macOS could not register the login item. Check 'lightnow gateway status' before retrying."
        ),
        "BROWSER_PROFILE_INCOMPLETE": (
            "Run 'lightnow gateway profiles' to find a prepared connection, or configure the client first."
        ),
        "NAMED_SCOPE_MISMATCH": (
            "Sign in again for this connection's original account and environment; "
            "the current CLI account cannot replace it."
        ),
        "NATIVE_MANAGEMENT_HTTP_401": "Sign in again for this connection's original account, then retry.",
        "NATIVE_MANAGEMENT_HTTP_403": (
            "This account cannot manage the selected connection. "
            "Ask your organization administrator to check access."
        ),
    }
    if code in hints:
        typer.echo(hints[code], err=True)


def selected_setup(
    session_id: str,
    issuer: str,
    registry_url: str,
    expected_subject: str,
    expected_user: str,
    tenant_id: str,
    gateway: str,
    gateway_id: str,
    target_id: str | None,
    settings_path: Optional[Path],
    client: SetupClient = SetupClient.CLAUDE,
) -> NativeSetup | BrowserSetup:
    if os.name not in {"posix", "nt"}:
        raise NativeSetupError("NATIVE_CONFIG_OS_UNSUPPORTED")
    if client.is_browser:
        if target_id is not None:
            raise NativeSetupError("BROWSER_PROFILE_TARGET_UNSUPPORTED")
        if settings_path is not None:
            raise NativeSetupError("BROWSER_PROFILE_OWNS_ITS_PATH")
    elif client == SetupClient.CODEX:
        if settings_path is None or not re.fullmatch(
            r"[A-Za-z0-9_-]+\.config\.toml", settings_path.name
        ):
            raise NativeSetupError("EXPLICIT_CODEX_PROFILE_REQUIRED")
        if target_id is not None:
            raise NativeSetupError("NATIVE_CODEX_TARGET_UNSUPPORTED")
    elif target_id is None:
        raise NativeSetupError("INVALID_GATEWAY_TARGET")
    if not re.fullmatch(r"[a-f0-9]{24}", session_id):
        raise NativeSetupError("EXPLICIT_NAMED_SESSION_REQUIRED")
    tenant = str(UUID(tenant_id))
    url = httpx.URL(registry_url)
    if url.scheme != "https" and not (url.scheme == "http" and url.host == "127.0.0.1"):
        raise NativeSetupError("EXPLICIT_REGISTRY_TLS_REQUIRED")
    if client.is_browser:
        private_directory(config_manager.config_dir)
        private_directory(config_manager.sessions_dir)
    path = config_manager.sessions_dir / (session_id + ".json")
    if path.is_symlink():
        raise NativeSetupError("UNSAFE_NAMED_SESSION_PATH")
    session = CliSession.load(path)
    if (
        session.session_id != session_id
        or session.issuer != issuer
        or session.subject != expected_subject
        or session.raw.get("registry_api_url") != registry_url.rstrip("/")
        or session.tenant_id is not None
    ):
        raise NativeSetupError("NAMED_SCOPE_MISMATCH")
    claims = session.token_claims()
    if (
        claims.get("iss") != issuer
        or claims.get("sub") != expected_subject
        or claims.get("preferred_username") != expected_user
    ):
        raise NativeSetupError("EXPECTED_USER_MISMATCH")
    ca = discover_local_lightnow_ca_file(registry_url)
    registry = RegistryApiClient(
        RegistryApiConfig(
            base_url=HttpUrl(registry_url),
            use_cli_session=True,
            cli_session_path=str(path),
            expected_issuer=issuer,
            expected_subject=expected_subject,
            cli_tenant_id=tenant,
            include_secrets=False,
            ca_file=str(ca) if ca else None,
        )
    )
    bindings = {
        "registry": registry,
        "installation_id": config_manager.get_or_create_device_installation_id(),
        "session_id": session_id,
        "expected_user": expected_user,
        "tenant_id": tenant,
        "gateway": gateway,
        "gateway_id": gateway_id,
        "manager": config_manager,
        "client": client,
    }
    if client.is_browser:
        return BrowserSetup(**bindings)
    return NativeSetup(
        **bindings,
        target_id=target_id,
        settings=settings_path
        or Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        .expanduser()
        .joinpath("settings.json"),
        project_dir=Path.cwd(),
    )


def clients() -> None:
    """List browser connections supported on this device."""
    found = installed_browsers()
    for client, name in BROWSER_LABELS.items():
        if client == SetupClient.WINDOWS_PROXY and sys.platform != "win32":
            continue
        available = (
            client in found
            or client == SetupClient.WINDOWS_PROXY
            or (client == SetupClient.MACOS_PROXY and sys.platform == "darwin")
        )
        typer.echo(f"{name} ({client}) · {'installed' if available else 'unavailable'}")


def _management_setup(
    profile: str | None,
    client: SetupClient | None,
    session: str | None,
    issuer: str | None,
    registry: str | None,
    expected_subject: str | None,
    expected_user: str | None,
    tenant: str | None,
    gateway: str | None,
    gateway_id: str | None,
    target: str | None,
    settings_path: Path | None,
) -> NativeSetup | BrowserSetup:
    explicit = {
        "session": session,
        "issuer": issuer,
        "registry": registry,
        "expected-subject": expected_subject,
        "expected-user": expected_user,
        "tenant": tenant,
        "gateway": gateway,
        "gateway-id": gateway_id,
    }
    if profile is not None or not any(value is not None for value in explicit.values()):
        if any(
            value is not None for value in (*explicit.values(), target, settings_path)
        ):
            raise typer.BadParameter(
                "Choose a saved --profile or supply enrollment options; do not combine them."
            )
        return selected_browser_profile(select_profile(profile, client))
    missing = ["--" + key for key, value in explicit.items() if not value]
    if missing:
        raise typer.BadParameter(
            "Initial enrollment needs administrator-provided values for "
            + ", ".join(missing)
            + ". For a saved browser connection, omit enrollment options and choose --client instead."
        )
    # Each value is checked before invoking the existing named-session validator.
    assert session and issuer and registry and expected_subject and expected_user
    assert tenant and gateway and gateway_id
    return selected_setup(
        session,
        issuer,
        registry,
        expected_subject,
        expected_user,
        tenant,
        gateway,
        gateway_id,
        target,
        settings_path,
        client or SetupClient.CLAUDE,
    )


def configure(
    session: str | None = typer.Option(
        None,
        help="Initial enrollment only: named LightNow session from your administrator.",
        rich_help_panel="Initial enrollment",
    ),
    issuer: str | None = typer.Option(
        None,
        help="LightNow sign-in URL from your administrator.",
        rich_help_panel="Initial enrollment",
    ),
    registry: str | None = typer.Option(
        None,
        help="Registry API URL from your administrator.",
        rich_help_panel="Initial enrollment",
    ),
    expected_subject: str | None = typer.Option(
        None,
        help="Expected LightNow user subject.",
        rich_help_panel="Initial enrollment",
    ),
    expected_user: str | None = typer.Option(
        None, help="Expected LightNow username.", rich_help_panel="Initial enrollment"
    ),
    tenant: str | None = typer.Option(
        None,
        help="Organization ID from your administrator.",
        rich_help_panel="Initial enrollment",
    ),
    gateway: str | None = typer.Option(
        None,
        help="HTTPS address of your AI Gateway.",
        rich_help_panel="Initial enrollment",
    ),
    gateway_id: str | None = typer.Option(
        None,
        help="Gateway ID from your administrator.",
        rich_help_panel="Initial enrollment",
    ),
    target: Optional[str] = typer.Option(
        None,
        help="Anthropic target for Claude connections.",
    ),
    expires_at: Optional[str] = typer.Option(
        None,
        help="Required for native credentials. Omit for browser profile preparation.",
    ),
    settings_path: Optional[Path] = typer.Option(
        None,
        help="Path to the settings file. Defaults to your client's settings.",
    ),
    device_name: Optional[str] = typer.Option(
        None,
        help="Optional friendly device name, saved through the existing inventory.",
    ),
    replace: bool = typer.Option(
        False,
        help="Explicitly replace an existing credential; lost responses never replay it.",
    ),
    client: SetupClient | None = typer.Option(
        None,
        help="Select a saved browser by client; initial native enrollment defaults to Claude.",
    ),
    prepare_firefox_trust: bool = typer.Option(
        False, help="Provision certificates only inside the dedicated Firefox profile."
    ),
    prepare_firefox_existing_profile: bool = typer.Option(
        False,
        help="Prepare certificate files for manual import into an existing Firefox profile.",
    ),
    prepare_chrome_trust: bool = typer.Option(
        False,
        help="Open the dedicated Chrome profile's certificate manager for the guided import.",
    ),
    prepare_claude_web: bool = typer.Option(
        False,
        help="Prepare a scoped Claude Web certificate for the device proxy.",
    ),
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
) -> None:
    """Update a saved browser connection, or enroll a client with administrator-provided settings."""
    try:
        setup = None
        if profile is not None or not any(
            value is not None
            for value in (
                session,
                issuer,
                registry,
                expected_subject,
                expected_user,
                tenant,
                gateway,
                gateway_id,
            )
        ):
            setup = _management_setup(
                profile,
                client,
                session,
                issuer,
                registry,
                expected_subject,
                expected_user,
                tenant,
                gateway,
                gateway_id,
                target,
                settings_path,
            )
            client = setup.client
        else:
            client = client or SetupClient.CLAUDE
        if (
            prepare_firefox_trust or prepare_firefox_existing_profile
        ) and client != SetupClient.FIREFOX:
            raise NativeSetupError("BROWSER_TRUST_REQUIRES_FIREFOX")
        if prepare_firefox_trust and prepare_firefox_existing_profile:
            raise NativeSetupError("FIREFOX_ENROLLMENT_MODE_CONFLICT")
        if prepare_chrome_trust and client != SetupClient.CHROME:
            raise NativeSetupError("BROWSER_TRUST_REQUIRES_CHROME")
        if prepare_claude_web and not client.is_device_proxy:
            raise NativeSetupError("CLAUDE_WEB_REQUIRES_MACOS_PROXY")
        if client.is_browser:
            if expires_at is not None or replace:
                raise NativeSetupError("BROWSER_PROFILE_PREPARATION_ONLY")
        elif expires_at is None:
            raise NativeSetupError("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
        if setup is None:
            setup = _management_setup(
                profile,
                client,
                session,
                issuer,
                registry,
                expected_subject,
                expected_user,
                tenant,
                gateway,
                gateway_id,
                target,
                settings_path,
            )
        if isinstance(setup, BrowserSetup):
            password = None
            if prepare_firefox_existing_profile:
                password = typer.prompt(
                    "Firefox certificate import password (at least eight characters)",
                    hide_input=True,
                    confirmation_prompt=True,
                ).encode()
            name = asyncio.run(
                setup.configure(
                    device_name=device_name,
                    prepare_firefox_trust=prepare_firefox_trust,
                    firefox_enrollment_password=password,
                    **({"prepare_claude_web": True} if prepare_claude_web else {}),
                )
            )
            if client.is_device_proxy:
                trust = ServerTrust(setup.profile_dir / "transport")
                typer.echo(f"Prepared LightNow's {BROWSER_LABELS[client]} for {name}.")
                typer.echo(f"Server certificate · {trust.server_certificate}")
                typer.echo(
                    f"Server certificate SHA-256 · {trust.server_certificate_fingerprint}"
                )
                typer.echo(f"Server CA · {trust.server_ca}")
                typer.echo(f"Server CA SHA-256 · {trust.server_ca_fingerprint}")
                if prepare_claude_web:
                    claude = device_trust(setup.profile_dir, CLAUDE_WEB_HOST)
                    typer.echo(f"Claude Web certificate · {claude.server_certificate}")
                    typer.echo(
                        f"Claude Web certificate SHA-256 · {claude.server_certificate_fingerprint}"
                    )
                    typer.echo(f"Claude Web CA · {claude.server_ca}")
                    typer.echo(
                        f"Claude Web CA SHA-256 · {claude.server_ca_fingerprint}"
                    )
                return
            if prepare_firefox_existing_profile:
                trust = FirefoxTrust(setup.profile_dir / "transport")
                typer.echo(
                    f"Prepared a LightNow identity for an existing Firefox profile on {name}."
                )
                typer.echo(f"Server CA · {trust.server_ca}")
                typer.echo(f"Server CA SHA-256 · {trust.server_ca_fingerprint}")
                typer.echo(f"Client enrollment bundle · {trust.client_enrollment}")
                return
            status = (
                "Profile certificate trust is ready. Gateway routing awaits activation."
                if prepare_firefox_trust
                else ("Gateway routing and certificate trust await activation.")
            )
            typer.echo(
                f"Prepared a dedicated LightNow {BROWSER_LABELS[client]} profile for {name}. {status}"
            )
            if prepare_chrome_trust:
                status_code = asyncio.run(
                    open_chrome_trust(setup, _guide_chrome_import)
                )
                if status_code:
                    raise typer.Exit(status_code)
            return
        assert expires_at is not None
        name = asyncio.run(
            setup.configure(expires_at, device_name=device_name, replace=replace)
        )
    except (
        NativeSetupError,
        RegistryApiError,
        ValueError,
        OSError,
        httpx.HTTPError,
    ) as error:
        code = (
            str(error)
            if isinstance(error, (NativeSetupError, RegistryApiError))
            else "SETUP_UNAVAILABLE"
        )
        safe_code = (
            code if re.fullmatch(r"[A-Z0-9_]{1,80}", code) else "SETUP_UNAVAILABLE"
        )
        if client is not None and client.is_browser:
            typer.echo(
                f"{BROWSER_LABELS[client]} profile setup failed ({safe_code}).",
                err=True,
            )
            _failure_hint(safe_code)
            raise typer.Exit(1) from None
        typer.echo(
            ("Codex" if client == SetupClient.CODEX else "Claude")
            + " setup failed ("
            + safe_code
            + "). Check your account, workspace and client settings. "
            "Use explicit --replace after reloading a lost issuance; REVOKE_REQUIRED needs device-credential revocation.",
            err=True,
        )
        _failure_hint(safe_code)
        raise typer.Exit(1) from None
    if client == SetupClient.CODEX:
        profile = setup.settings.name.removesuffix(".config.toml")
        typer.echo(f"Configured Codex for {name}.")
        command_hints(
            err_console,
            (
                f"codex --profile {profile}",
                "Start Codex with its existing ChatGPT sign-in",
            ),
        )
    else:
        typer.echo(f"Configured Claude Code for {name}.")
        command_hints(
            err_console,
            ("claude", "Start Claude Code with its existing provider sign-in"),
        )


def revoke(
    session: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    issuer: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    registry: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    expected_subject: str | None = typer.Option(
        None, rich_help_panel="Initial enrollment"
    ),
    expected_user: str | None = typer.Option(
        None, rich_help_panel="Initial enrollment"
    ),
    tenant: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    gateway: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    gateway_id: str | None = typer.Option(None, rich_help_panel="Initial enrollment"),
    target: Optional[str] = typer.Option(None),
    settings_path: Optional[Path] = typer.Option(None),
    client: SetupClient | None = typer.Option(
        None, help="Select a saved connection by client."
    ),
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
) -> None:
    """Revoke an owned credential or detach a prepared browser profile."""
    try:
        setup = _management_setup(
            profile,
            client,
            session,
            issuer,
            registry,
            expected_subject,
            expected_user,
            tenant,
            gateway,
            gateway_id,
            target,
            settings_path,
        )
        client = setup.client
        asyncio.run(setup.revoke())
    except (
        NativeSetupError,
        RegistryApiError,
        ValueError,
        OSError,
        httpx.HTTPError,
    ) as error:
        if client is not None and client.is_browser:
            code = (
                str(error)
                if isinstance(error, NativeSetupError)
                else "SETUP_UNAVAILABLE"
            )
            typer.echo(f"LightNow browser profile detach failed ({code}).", err=True)
            raise typer.Exit(1) from None
        typer.echo(
            "Credential revocation failed. Reload the selected device credential metadata and retry.",
            err=True,
        )
        raise typer.Exit(1) from None
    if client.is_browser:
        typer.echo(
            "LightNow browser profile detached. Its browser data is retained in the private profile directory."
        )
    else:
        typer.echo(
            "LightNow AI credential revoked. Provider sign-in and MCP configuration were preserved."
        )


def selected_browser_profile(profile: str) -> BrowserSetup:
    selected = re.fullmatch(
        r"(firefox|chrome|macos-proxy|windows-proxy)-[a-f0-9]{32}", profile
    )
    if selected is None:
        raise NativeSetupError("EXPLICIT_BROWSER_PROFILE_REQUIRED")
    client = SetupClient(selected[1])
    root = config_manager.config_dir / "browser-profiles"
    for directory in (
        config_manager.config_dir,
        config_manager.sessions_dir,
        root,
        root / profile,
    ):
        private_directory(directory)
    record, _ = private_object(root / profile / "lightnow-ai.json")
    binding = record.get("binding")
    if (
        not isinstance(binding, dict)
        or set(binding)
        != {
            "client",
            "session_id",
            "issuer",
            "subject",
            "registry_url",
            "scope_type",
            "tenant_identifier",
            "gateway_origin",
            "gateway_id",
        }
        or not all(isinstance(value, str) and value for value in binding.values())
    ):
        raise NativeSetupError("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
    session_id = binding["session_id"]
    if not re.fullmatch(r"[a-f0-9]{24}", session_id) or binding["client"] != client:
        raise NativeSetupError("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
    session_file = config_manager.sessions_dir / (session_id + ".json")
    if session_file.is_symlink():
        raise NativeSetupError("UNSAFE_NAMED_SESSION_PATH")
    user = CliSession.load(session_file).token_claims().get("preferred_username")
    if not isinstance(user, str) or not user:
        raise NativeSetupError("EXPECTED_USER_MISMATCH")
    setup = selected_setup(
        session_id,
        binding["issuer"],
        binding["registry_url"],
        binding["subject"],
        user,
        binding["tenant_identifier"],
        binding["gateway_origin"],
        binding["gateway_id"],
        None,
        None,
        client,
    )
    if not isinstance(setup, BrowserSetup) or setup.profile_dir != root / profile:
        raise NativeSetupError("BROWSER_PROFILE_OWNERSHIP_CONFLICT")
    return setup


def _guide_chrome_import(certificate: Path, fingerprint: str) -> None:
    typer.echo(
        "In the LightNow Chrome window, open chrome://certificate-manager/localcerts/usercerts."
    )
    typer.echo("Select Import to Trusted Certificates.")
    typer.echo(f"Certificate · {certificate}")
    typer.echo(f"SHA-256 · {fingerprint}")
    typer.echo(
        "Quit this Chrome instance after importing, then run ai-gateway-browser."
    )


def _show_chrome_pairing(username: str, code: str) -> None:
    try:
        with open("/dev/tty", "w", encoding="utf-8") as terminal:
            terminal.write(
                "In the LightNow Chrome window, open https://chatgpt.com/.\n"
            )
            terminal.write(
                f"At the local proxy prompt, enter username {username} and password {code}.\n"
            )
            terminal.write("The password is valid only for this launch.\n")
    except OSError:
        raise NativeSetupError("CHROME_INTERACTIVE_TERMINAL_REQUIRED") from None


def browser(
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
    expires_at: str | None = typer.Option(
        None,
        help="Required for browser profiles. Device proxies renew automatically.",
    ),
    kernel: Path | None = typer.Option(
        None, help="Path to an administrator-approved routing binary."
    ),
    listen_port: int | None = typer.Option(
        None,
        min=1024,
        max=65535,
        help="Serve a Firefox identity or a device proxy on this loopback port.",
    ),
    claude_web: bool = typer.Option(
        False, help="Enable Claude Web on the shared proxy."
    ),
    chatgpt_web: bool = typer.Option(
        True, help="Include ChatGPT Web in the shared proxy's destination selection."
    ),
    client: SetupClient | None = typer.Option(
        None, help="Choose chrome, firefox, macos-proxy or windows-proxy."
    ),
) -> None:
    """Open a prepared browser profile or serve an enrolled local proxy."""
    try:
        profile = select_profile(profile, client)
        setup = selected_browser_profile(profile)
        if (claude_web or not chatgpt_web) and not setup.client.is_device_proxy:
            raise NativeSetupError("CLAUDE_WEB_REQUIRES_MACOS_PROXY")
        if setup.client.is_device_proxy:
            if expires_at is not None:
                raise NativeSetupError("MACOS_PROXY_RENEWS_AUTOMATICALLY")
            status = asyncio.run(
                serve_macos_proxy(
                    setup,
                    kernel,
                    listen_port or 9156,
                    typer.echo,
                    claude_web=claude_web,
                    chatgpt_web=chatgpt_web,
                )
            )
        elif expires_at is None:
            raise NativeSetupError("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
        elif listen_port is not None:
            status = asyncio.run(
                serve_firefox(setup, kernel, expires_at, listen_port, typer.echo)
            )
        elif setup.client == SetupClient.CHROME:
            status = asyncio.run(
                launch_chrome(setup, kernel, expires_at, _show_chrome_pairing)
            )
        else:
            status = asyncio.run(launch_firefox(setup, kernel, expires_at))
    except (
        NativeSetupError,
        RegistryApiError,
        ValueError,
        OSError,
        RuntimeError,
        httpx.HTTPError,
    ) as error:
        code = (
            str(error)
            if isinstance(error, (NativeSetupError, RegistryApiError))
            else "BROWSER_LAUNCH_UNAVAILABLE"
        )
        safe_code = (
            code
            if re.fullmatch(r"[A-Z0-9_]{1,80}", code)
            else "BROWSER_LAUNCH_UNAVAILABLE"
        )
        if safe_code in {
            "CHROME_PROFILE_TRUST_REQUIRED",
            "CHROME_PROFILE_TRUST_OR_PAIRING_REQUIRED",
        }:
            typer.echo(
                "Run Chrome setup with --prepare-chrome-trust, import the displayed certificate, "
                "and enter the current launch password at the local proxy prompt.",
                err=True,
            )
        if safe_code == "CHROME_PROFILE_PROXY_CERTIFICATE_REJECTED":
            typer.echo(
                "Chrome rejected the local proxy certificate. Run Chrome setup with "
                "--prepare-chrome-trust and import the displayed certificate into "
                "Trusted Certificates in the LightNow Chrome profile.",
                err=True,
            )
        if safe_code == "CHROME_PROFILE_IN_USE":
            typer.echo(
                "Quit the existing LightNow Chrome instance and try again.", err=True
            )
        typer.echo(f"LightNow browser launch failed ({safe_code}).", err=True)
        _failure_hint(safe_code)
        raise typer.Exit(1) from None
    if status:
        raise typer.Exit(status)


def browser_agent(
    profile: str | None = typer.Option(
        None,
        hidden=True,
    ),
    expires_at: str | None = typer.Option(
        None, help="Future expiry. Required when installing the login item."
    ),
    listen_port: int | None = typer.Option(None, min=1024, max=65535),
    remove: bool = typer.Option(False, help="Remove this identity's login item."),
    claude_web: bool = typer.Option(
        False, help="Enable Claude Web on the shared proxy."
    ),
    chatgpt_web: bool = typer.Option(
        True, help="Include ChatGPT Web in the shared proxy's destination selection."
    ),
    client: SetupClient | None = typer.Option(
        None, help="Choose firefox or macos-proxy without knowing its ID."
    ),
) -> None:
    """Install or remove the macOS login item for an enrolled proxy."""
    try:
        profile = select_profile(profile, client, agents_only=True)
        is_device = profile.startswith("macos-proxy-")
        if is_device and not remove:
            from ..macos_network_proxy import require_idle_routing

            require_idle_routing()
        if (claude_web or not chatgpt_web) and (not is_device or remove):
            raise NativeSetupError("CLAUDE_WEB_REQUIRES_MACOS_PROXY")
        if not chatgpt_web and not claude_web:
            raise NativeSetupError("MACOS_PROXY_REQUIRES_BROWSER_TARGET")
        if remove:
            if expires_at is not None:
                raise NativeSetupError("FIREFOX_AGENT_REMOVE_WITH_EXPIRY")
        else:
            if is_device and expires_at is not None:
                raise NativeSetupError("MACOS_PROXY_RENEWS_AUTOMATICALLY")
            if not is_device and expires_at is None:
                raise NativeSetupError("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
            setup = selected_browser_profile(profile)
            if claude_web:
                private_directory(
                    device_trust(setup.profile_dir, CLAUDE_WEB_HOST).directory
                )
            if (
                not is_device
                and setup.read_receipt().get("state") != FIREFOX_EXISTING_PROFILE_STATE
            ):
                raise NativeSetupError("FIREFOX_AGENT_REQUIRES_EXISTING_PROFILE")
            asyncio.run(setup.verify_session())
        port = listen_port or (9156 if is_device else 9155)
        if is_device and not remove:
            change_firefox_agent(
                profile,
                port=port,
                expiry=expires_at,
                install_device=True,
                claude_web=claude_web,
                chatgpt_web=chatgpt_web,
            )
        else:
            change_firefox_agent(profile, port=port, expiry=expires_at)
    except (
        NativeSetupError,
        RegistryApiError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
        httpx.HTTPError,
    ) as error:
        code = str(error) if isinstance(error, NativeSetupError) else ""
        if not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
            code = "FIREFOX_AGENT_UNAVAILABLE"
        typer.echo(
            f"LightNow proxy login item configuration failed ({code}).", err=True
        )
        _failure_hint(code)
        raise typer.Exit(1) from None
    action = "Removed" if remove else "Installed"
    label = "macOS proxy" if is_device else "Firefox"
    typer.echo(f"{action} LightNow {label} login item.")
    if remove:
        typer.echo(
            "The login item has been removed. Browser data and certificates are retained."
        )
    else:
        command_hints(
            err_console, ("lightnow gateway status", "Check the proxy login item")
        )
        typer.echo("Verify a permitted request and a policy block in your browser.")
