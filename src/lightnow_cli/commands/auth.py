"""Authentication commands."""

import asyncio
import base64
import hashlib
import json
import secrets
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional, cast

import httpx
import jwt
import typer
from rich.console import Console
from typing_extensions import Annotated

from lightnow_proxy.registry import (
    CliSession,
    RegistryApiError,
    load_cli_session,
    validate_cli_session_binding,
)

from ..config import (
    DEFAULT_ADMIN_API_URL,
    DEFAULT_CLIENT_ID,
    DEFAULT_ISSUER,
    DEFAULT_REGISTRY_API_URL,
    LOCAL_ADMIN_API_URL,
    LOCAL_ISSUER,
    LOCAL_REGISTRY_API_URL,
    config_manager,
)
from ..target import ConnectionTarget, load_target, validate_https_url

console = Console()
app = typer.Typer(help="Authentication commands")

AUTH_HTTP_TIMEOUT = 30.0
ACCESS_TOKEN_EXPIRED_MESSAGE = (
    "Access token has expired. Please run 'lightnow login' again."
)
NOT_AUTHENTICATED_MESSAGE = "Not authenticated. Run 'lightnow login' first."


class AuthError(Exception):
    """Authentication error."""

    pass


class AccessTokenExpired(AuthError):
    """The stored access token is expired and cannot be refreshed."""


def describe_http_error(error: httpx.HTTPError) -> str:
    """Return a useful message for httpx errors that may stringify empty."""
    message = str(error).strip()
    if message:
        return message
    return error.__class__.__name__


def open_authorization_url(verification_uri: str) -> bool:
    """Open the device authorization URL in the user's browser."""
    return webbrowser.open(verification_uri, new=2, autoraise=True)


def generate_pkce_verifier() -> str:
    """Generate a PKCE verifier suitable for public-device clients."""
    return secrets.token_urlsafe(64)[:128]


def pkce_challenge(verifier: str) -> str:
    """Return the S256 PKCE challenge for a verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


async def discover_oidc_endpoints(issuer: str) -> Dict[str, str]:
    """Discover the OIDC endpoints required by the CLI."""
    try:
        issuer = validate_https_url(issuer)
    except ValueError:
        raise AuthError("OIDC issuer must be a credential-free HTTPS URL.") from None
    async with httpx.AsyncClient(timeout=AUTH_HTTP_TIMEOUT) as client:
        try:
            discovery_response = await client.get(
                f"{issuer}/.well-known/openid-configuration"
            )
            discovery_response.raise_for_status()
            discovery = discovery_response.json()
            if not isinstance(discovery, dict):
                raise AuthError("OIDC discovery response is not a JSON object")
            if discovery.get("issuer") != issuer:
                raise AuthError(
                    "OIDC discovery issuer does not match the selected issuer."
                )
        except httpx.HTTPError as e:
            raise AuthError(
                f"Failed to discover OIDC endpoints: {describe_http_error(e)}"
            ) from e

    device_authorization_endpoint = discovery.get("device_authorization_endpoint")
    token_endpoint = discovery.get("token_endpoint")
    userinfo_endpoint = discovery.get("userinfo_endpoint")

    if not device_authorization_endpoint or not token_endpoint:
        raise AuthError("OIDC provider does not support device code flow")

    try:
        endpoints = {
            "device_authorization_endpoint": validate_https_url(
                device_authorization_endpoint
            ),
            "token_endpoint": validate_https_url(token_endpoint),
        }
        if userinfo_endpoint is not None:
            endpoints["userinfo_endpoint"] = validate_https_url(userinfo_endpoint)
    except ValueError:
        raise AuthError(
            "OIDC discovery endpoints must be credential-free HTTPS URLs."
        ) from None
    return endpoints


async def device_code_flow(issuer: str, client_id: str) -> Dict[str, Any]:
    """Perform OIDC Device Code Flow authentication."""
    endpoints = await discover_oidc_endpoints(issuer)
    code_verifier = generate_pkce_verifier()
    async with httpx.AsyncClient(timeout=AUTH_HTTP_TIMEOUT) as client:
        # Start device authorization
        try:
            device_response = await client.post(
                endpoints["device_authorization_endpoint"],
                data={
                    "client_id": client_id,
                    "scope": "openid profile email organization:*",
                    "code_challenge": pkce_challenge(code_verifier),
                    "code_challenge_method": "S256",
                },
            )
            device_response.raise_for_status()
            device_data = device_response.json()

        except httpx.HTTPError as e:
            raise AuthError(
                f"Failed to start device authorization: {describe_http_error(e)}"
            )

        # Show user instructions
        console.print("\n[bold blue]Device Authorization Required[/bold blue]")
        verification_uri = (
            device_data.get("verification_uri_complete")
            or device_data["verification_uri"]
        )
        browser_opened = open_authorization_url(verification_uri)
        if browser_opened:
            console.print(f"Opened browser: [link]{verification_uri}[/link]")
        else:
            console.print(f"Please visit: [link]{verification_uri}[/link]")
        if not device_data.get("verification_uri_complete"):
            console.print(
                f"And enter code: [bold green]{device_data['user_code']}[/bold green]"
            )
        console.print("\nWaiting for authorization...")

        # Poll for token
        interval = device_data.get("interval", 5)
        expires_in = device_data.get("expires_in", 1800)
        start_time = time.time()

        while time.time() - start_time < expires_in:
            await asyncio.sleep(interval)

            try:
                token_response = await client.post(
                    endpoints["token_endpoint"],
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": device_data["device_code"],
                        "client_id": client_id,
                        "code_verifier": code_verifier,
                    },
                )

                if token_response.status_code == 200:
                    token_data = token_response.json()
                    if not isinstance(token_data, dict):
                        raise AuthError("OIDC token response is not a JSON object")
                    return cast(Dict[str, Any], token_data)
                elif token_response.status_code == 400:
                    error_data = token_response.json()
                    error = error_data.get("error", "unknown_error")

                    if error == "authorization_pending":
                        continue
                    elif error == "slow_down":
                        interval += 5
                        continue
                    elif error == "expired_token":
                        raise AuthError("Device code expired")
                    else:
                        raise AuthError(f"Authorization failed: {error}")

            except httpx.HTTPError as e:
                raise AuthError(f"Failed to poll for token: {describe_http_error(e)}")

        raise AuthError("Authorization timed out")


async def refresh_access_token(
    issuer: str, client_id: str, refresh_token: str
) -> Dict[str, Any]:
    """Refresh the access token using the stored refresh token."""
    endpoints = await discover_oidc_endpoints(issuer)
    async with httpx.AsyncClient(timeout=AUTH_HTTP_TIMEOUT) as client:
        try:
            token_response = await client.post(
                endpoints["token_endpoint"],
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": refresh_token,
                },
            )
        except httpx.HTTPError as e:
            raise AuthError(
                f"Failed to refresh access token: {describe_http_error(e)}"
            ) from e

    if token_response.status_code == 200:
        token_data = token_response.json()
        if not isinstance(token_data, dict):
            raise AuthError("OIDC refresh response is not a JSON object")
        return cast(Dict[str, Any], token_data)

    if token_response.status_code == 400:
        error = token_response.json().get("error")
        if error in {"invalid_grant", "invalid_request"}:
            raise AccessTokenExpired(ACCESS_TOKEN_EXPIRED_MESSAGE)

    raise AuthError(
        f"Failed to refresh access token: HTTP {token_response.status_code}"
    )


def get_user_info(token: str) -> Optional[Dict[str, Any]]:
    """Extract unverified display information from a JWT token."""
    try:
        payload = jwt.decode(token, options={"verify_signature": False})
        return {
            "sub": payload.get("sub"),
            "email": payload.get("email"),
            "name": payload.get("name"),
            "preferred_username": payload.get("preferred_username"),
            "exp": payload.get("exp"),
        }
    except jwt.InvalidTokenError:
        return None


def is_token_expired(token: str) -> bool:
    """Check the current access token's own exp claim.

    The exp value is used only as a local refresh hint. Identity data is not
    trusted from the unsigned local decode.
    """
    claims = get_user_info(token)
    exp = claims.get("exp") if claims else None
    if exp is None:
        return False
    return time.time() >= float(exp)


async def fetch_user_info(issuer: str, token: str) -> Dict[str, Any]:
    """Fetch verified user information from the OIDC userinfo endpoint."""
    endpoints = await discover_oidc_endpoints(issuer)
    userinfo_endpoint = endpoints.get("userinfo_endpoint")
    if not userinfo_endpoint:
        raise AuthError("OIDC provider does not expose a userinfo endpoint.")

    async with httpx.AsyncClient(timeout=AUTH_HTTP_TIMEOUT) as client:
        try:
            response = await client.get(
                userinfo_endpoint,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise AuthError(
                f"Failed to fetch user information: {describe_http_error(exc)}"
            ) from exc

    if response.status_code == 401:
        raise AccessTokenExpired(ACCESS_TOKEN_EXPIRED_MESSAGE)
    if response.status_code >= 400:
        raise AuthError(
            f"Failed to fetch user information: HTTP {response.status_code}"
        )

    payload = response.json()
    if not isinstance(payload, dict):
        raise AuthError("OIDC userinfo response is not a JSON object")
    return cast(Dict[str, Any], payload)


def refresh_current_session() -> str:
    """Refresh and persist the current CLI session access token."""
    return asyncio.run(async_refresh_current_session())


async def async_refresh_current_session() -> str:
    """Refresh through the same file lifecycle used by the local MCP engine."""
    config = config_manager.load_config()
    if not config.refresh_token:
        raise AccessTokenExpired(ACCESS_TOKEN_EXPIRED_MESSAGE)
    expected_binding = config_manager.connection_binding(config)
    subject = config_manager._subject(config)
    path = (
        config_manager.sessions_dir / f"{config.active_session_id}.json"
        if config.active_session_id
        else config_manager.config_file
    )

    def validate(session: CliSession) -> None:
        if config.active_session_id and (
            not session.subject
            or session.session_id != config.active_session_id
            or config_manager._session_id(
                config_manager._target(config), session.subject
            )
            != config.active_session_id
        ):
            raise RegistryApiError(
                "LightNow named session does not match the selected target and account."
            )
        validate_cli_session_binding(
            session,
            expected_issuer=config.issuer or DEFAULT_ISSUER,
            expected_subject=subject,
        )
        for field in ("client_id", "registry_api_url", "admin_api_url"):
            expected = getattr(config, field)
            actual = (
                session.raw.get(field)
                if config.active_session_id
                else session.raw.get(field, expected)
            )
            if actual != expected:
                raise RegistryApiError(
                    "LightNow session does not match the selected target."
                )

    async def refresh(
        session: CliSession, timeout_seconds: float, **kwargs: Any
    ) -> CliSession:
        # Retain CLI OIDC discovery rather than guessing a deployment token URL.
        token_data = await refresh_access_token(
            session.issuer, session.client_id, session.refresh_token or ""
        )
        token = token_data.get("access_token")
        if not isinstance(token, str) or not token:
            raise AuthError("OIDC refresh response did not include an access token.")
        rotated = token_data.get("refresh_token")
        return session.with_tokens(
            token, rotated if isinstance(rotated, str) and rotated else None
        )

    try:
        await load_cli_session(
            path,
            AUTH_HTTP_TIMEOUT,
            validate=validate,
            rejected_access_token=config.access_token,
            refresh=refresh,
        )
    except RegistryApiError as error:
        raise AuthError(str(error)) from None
    return cast(str, config_manager.refreshed_session_token(expected_binding))


def require_access_token() -> str:
    """Return a valid access token, refreshing it when possible."""
    config = config_manager.load_config()
    token = config.access_token
    if not token:
        raise AuthError(NOT_AUTHENTICATED_MESSAGE)
    if is_token_expired(token):
        return refresh_current_session()

    return token


async def async_require_access_token() -> str:
    """Async variant of require_access_token for API calls inside an event loop."""
    config = config_manager.load_config()
    token = config.access_token
    if not token:
        raise AuthError(NOT_AUTHENTICATED_MESSAGE)
    if is_token_expired(token):
        return await async_refresh_current_session()
    return token


def login(
    local: Annotated[
        bool,
        typer.Option(
            "--local",
            hidden=True,
        ),
    ] = False,
    issuer: Annotated[
        Optional[str],
        typer.Option(
            "--issuer",
            help="Override the LightNow OIDC issuer. Intended for development only.",
            hidden=True,
        ),
    ] = None,
    client_id: Annotated[
        Optional[str],
        typer.Option(
            "--client-id",
            help="Override the LightNow OIDC client. Intended for development only.",
            hidden=True,
        ),
    ] = None,
    target: Annotated[
        Optional[Path],
        typer.Option(
            "--target",
            help="Credential-free JSON connection target for an isolated environment.",
        ),
    ] = None,
    session_only: Annotated[
        bool,
        typer.Option(
            "--session-only",
            help="Save a named session while keeping your current LightNow selection.",
        ),
    ] = False,
) -> None:
    """Authenticate with LightNow."""
    try:
        if target is not None:
            if local or issuer is not None or client_id is not None:
                raise AuthError(
                    "--target cannot be combined with --local, --issuer or --client-id."
                )
            try:
                connection = load_target(target)
            except ValueError as exc:
                raise AuthError(str(exc)) from None
        else:
            resolved_issuer = LOCAL_ISSUER if local else DEFAULT_ISSUER
            if issuer is not None and issuer.rstrip("/") != resolved_issuer:
                raise AuthError("A custom issuer requires --target with both API URLs.")
            if client_id is not None and (
                not client_id
                or any(
                    character.isspace() or ord(character) < 32
                    for character in client_id
                )
            ):
                raise AuthError("Client ID must be a nonempty identifier.")
            connection = ConnectionTarget(
                resolved_issuer,
                client_id or DEFAULT_CLIENT_ID,
                LOCAL_REGISTRY_API_URL if local else DEFAULT_REGISTRY_API_URL,
                LOCAL_ADMIN_API_URL if local else DEFAULT_ADMIN_API_URL,
            )

        # Perform device code flow
        if local:
            console.print(
                "[bold blue]Starting local LightNow authentication...[/bold blue]"
            )
        else:
            console.print("[bold blue]Starting LightNow authentication...[/bold blue]")
        token_data = asyncio.run(
            device_code_flow(connection.issuer, connection.client_id)
        )
        token = token_data.get("access_token")
        if not isinstance(token, str) or token == "":
            raise AuthError("OIDC token response did not include an access token.")
        refresh_token = token_data.get("refresh_token")

        # Fetch user info from the issuer instead of trusting local JWT claims.
        user_info = asyncio.run(fetch_user_info(connection.issuer, token))
        subject = user_info.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            raise AuthError("OIDC userinfo response did not include a valid subject.")

        stored_refresh_token = refresh_token if isinstance(refresh_token, str) else None
        if session_only:
            session_id = config_manager.commit_login(
                connection, token, stored_refresh_token, user_info, select=False
            )
            console.print(f"Named LightNow session · {session_id}")
        else:
            config_manager.commit_login(
                connection, token, stored_refresh_token, user_info
            )

        console.print("[bold green]✓ Authentication successful![/bold green]")
        if user_info:
            name = (
                user_info.get("name")
                or user_info.get("preferred_username")
                or user_info.get("email")
            )
            if name:
                console.print(f"Logged in as: [bold]{name}[/bold]")

    except AuthError as e:
        console.print(f"[bold red]Authentication failed:[/bold red] {e}")
        raise typer.Exit(1)
    except Exception as e:
        console.print(f"[bold red]Unexpected error:[/bold red] {e}")
        raise typer.Exit(1)


def status() -> None:
    """Show current authentication status."""
    user_info = current_user_info()

    console.print("[bold green]Authenticated with LightNow[/bold green]")
    name = (
        user_info.get("name")
        or user_info.get("preferred_username")
        or user_info.get("email")
    )
    if name:
        console.print(f"Account: [bold]{name}[/bold]")

    email = user_info.get("email")
    if email:
        console.print(f"Email: [bold]{email}[/bold]")

    console.print(f"Context: [bold]{config_manager.context_display_name()}[/bold]")

    exp = user_info.get("exp")
    if exp:
        exp_time = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(exp))
        console.print(f"Token expires: [dim]{exp_time}[/dim]")


def whoami(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print machine-readable identity JSON"),
    ] = False,
) -> None:
    """Show current user information."""
    user_info = current_user_info()

    if json_output:
        typer.echo(json.dumps(user_info, indent=2, sort_keys=True))
        return

    # Display user information
    console.print("[bold blue]Current User Information:[/bold blue]")

    name = user_info.get("name")
    if name:
        console.print(f"Name: [bold]{name}[/bold]")

    email = user_info.get("email")
    if email:
        console.print(f"Email: [bold]{email}[/bold]")

    username = user_info.get("preferred_username")
    if username:
        console.print(f"Username: [bold]{username}[/bold]")

    sub = user_info.get("sub")
    if sub:
        console.print(f"Subject: [dim]{sub}[/dim]")

    exp = user_info.get("exp")
    if exp:
        exp_time = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(exp))
        console.print(f"Token expires: [dim]{exp_time}[/dim]")


def current_user_info() -> Dict[str, Any]:
    """Return current user info after verifying or refreshing the access token."""

    def fallback_claims_or_exit(token_value: str, exc: AuthError) -> Dict[str, Any]:
        claims = get_user_info(token_value)
        if claims is not None and claims.get("sub"):
            return claims
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    try:
        token = require_access_token()
    except AccessTokenExpired as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    except AuthError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise typer.Exit(1) from exc

    config = config_manager.load_config()
    try:
        return asyncio.run(fetch_user_info(config.issuer or DEFAULT_ISSUER, token))
    except AccessTokenExpired:
        try:
            token = refresh_current_session()
            config = config_manager.load_config()
            try:
                return asyncio.run(
                    fetch_user_info(config.issuer or DEFAULT_ISSUER, token)
                )
            except AuthError as exc:
                return fallback_claims_or_exit(token, exc)
        except AccessTokenExpired as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
    except AuthError as exc:
        return fallback_claims_or_exit(token, exc)


def logout() -> None:
    """Clear stored authentication token."""
    config_manager.clear_token()
    console.print("[green]✓ Logged out successfully[/green]")
