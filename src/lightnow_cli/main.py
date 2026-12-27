"""Main CLI application entry point."""

import typer
from typing_extensions import Annotated

from lightnow_proxy.main import app as proxy_app

from . import __version__, updates
from .commands import (
    ai_gateway,
    ai_gateway_config,
    auth,
    context,
    gateway,
    integrations,
    publish,
    query,
    runner,
)
from .commands import updates as update_commands
from .commands import validate
from .tls import configure_tls_trust_store

configure_tls_trust_store()

app = typer.Typer(
    name="lightnow",
    help="LightNow CLI - connect AI clients, manage the AI Gateway and publish MCP servers.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    epilog=(
        "[bold]Start here[/bold]\n\n"
        "[bold cyan]lightnow login[/bold cyan] — sign in.\n\n"
        "[bold cyan]lightnow context[/bold cyan] — choose your organization.\n\n"
        "[bold cyan]lightnow gateway --help[/bold cyan] — manage AI Gateway connections.\n\n"
        "[bold cyan]lightnow sync --client codex --local-proxy[/bold cyan] — connect MCP tools."
    ),
)

app.command("login", rich_help_panel="Account and organization")(auth.login)
app.command("logout", rich_help_panel="Account and organization")(auth.logout)
app.command("status", rich_help_panel="Account and organization")(auth.status)
app.command("whoami", rich_help_panel="Account and organization")(auth.whoami)
app.command("context", rich_help_panel="Account and organization")(context.context)
app.command("publish", rich_help_panel="MCP Registry")(publish.publish)
app.command("search", rich_help_panel="MCP Registry")(query.search_servers)
app.command("favorites", rich_help_panel="MCP Registry")(query.favorite_servers)
app.command("info", rich_help_panel="MCP Registry")(query.server_info)
app.command("validate", rich_help_panel="MCP Registry")(validate.validate)
app.command("import-config", rich_help_panel="MCP client connections")(
    integrations.import_config
)
app.command("sync", rich_help_panel="MCP client connections")(integrations.sync)
app.command("config-status", rich_help_panel="MCP client connections")(
    integrations.config_status
)
app.command("run", rich_help_panel="MCP client connections")(runner.run)
app.add_typer(proxy_app, name="proxy", rich_help_panel="MCP client connections")
app.add_typer(gateway.app, name="gateway", rich_help_panel="AI Gateway")
gateway.app.command("clients")(ai_gateway_config.clients)
gateway.app.command("open")(ai_gateway_config.browser)
gateway.app.command("configure", rich_help_panel="Enrollment and credentials")(
    ai_gateway_config.configure
)
gateway.app.command("revoke", rich_help_panel="Enrollment and credentials")(
    ai_gateway_config.revoke
)
gateway.app.command(
    "codex",
    context_settings={"allow_extra_args": True},
    rich_help_panel="Native AI clients",
)(ai_gateway.codex)
gateway.app.command(
    "claude",
    context_settings={"allow_extra_args": True},
    rich_help_panel="Native AI clients",
)(ai_gateway.claude)
gateway.app.command(
    "claude-desktop",
    context_settings={"allow_extra_args": True},
    rich_help_panel="Native AI clients",
)(ai_gateway.claude_desktop)
app.command(
    "ai-gateway-codex", hidden=True, context_settings={"allow_extra_args": True}
)(ai_gateway.codex)
app.command(
    "ai-gateway-claude", hidden=True, context_settings={"allow_extra_args": True}
)(ai_gateway.claude)
app.command(
    "ai-gateway-claude-desktop",
    hidden=True,
    context_settings={"allow_extra_args": True},
)(ai_gateway.claude_desktop)
app.command(ai_gateway.DESKTOP_CREDENTIAL_COMMAND, hidden=True)(
    ai_gateway.desktop_credential
)
app.command("ai-gateway-clients", hidden=True)(ai_gateway_config.clients)
app.command("ai-gateway-browser", hidden=True)(ai_gateway_config.browser)
app.command("ai-gateway-browser-agent", hidden=True)(ai_gateway_config.browser_agent)
app.command("ai-gateway-configure", hidden=True)(ai_gateway_config.configure)
app.command("ai-gateway-revoke", hidden=True)(ai_gateway_config.revoke)
app.command("update", rich_help_panel="Installation")(update_commands.update)
app.command("_refresh-update-state", hidden=True)(update_commands.refresh_update_state)


def version_callback(value: bool) -> None:
    """Print version and exit."""
    if value:
        typer.echo(f"LightNow CLI {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: Annotated[
        bool, typer.Option("--version", callback=version_callback, help="Show version")
    ] = False,
) -> None:
    """LightNow CLI."""
    # Login validates its complete target before any network or state mutation.
    if (
        ctx.invoked_subcommand
        not in {
            "proxy",
            "login",
            "gateway",
            "update",
            "ai-gateway-clients",
            "ai-gateway-browser",
            "ai-gateway-browser-agent",
            "ai-gateway-configure",
            "ai-gateway-revoke",
            ai_gateway.DESKTOP_CREDENTIAL_COMMAND,
        }
        and updates.should_check_automatically()
    ):
        outdated = updates.cached_outdated_packages(updates.read_update_state())
        if outdated:
            typer.echo(
                f"LightNow update available for {', '.join(outdated)}. Run `lightnow update`.",
                err=True,
            )
        updates.start_background_refresh()


def cli() -> None:
    """Run the LightNow command-line application."""
    app()


if __name__ == "__main__":
    cli()
