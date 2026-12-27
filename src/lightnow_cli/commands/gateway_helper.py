"""One-time native service setup; ordinary routing never requests admin rights."""

import plistlib
import subprocess
from pathlib import Path

import typer

from .. import macos_network_proxy as native
from ..native_setup import NativeSetupError

app = typer.Typer(
    help="Set up the macOS network helper once, then route without repeated admin prompts.",
    no_args_is_help=True,
)


def _failure(error: Exception) -> None:
    code = (
        str(error)
        if isinstance(error, NativeSetupError)
        else "MACOS_PROXY_HELPER_UNAVAILABLE"
    )
    typer.echo(f"Cannot manage the macOS Gateway helper ({code}).", err=True)
    if code == "MACOS_PROXY_HELPER_INTERACTIVE_SETUP_REQUIRED":
        typer.echo(
            "Run this command in an interactive terminal for the one-time administrator setup.",
            err=True,
        )
    elif code == "MACOS_PROXY_LIFECYCLE_BUSY":
        typer.echo(
            "Another Gateway setup, start or stop is running. Wait for it to finish and retry.",
            err=True,
        )
    raise typer.Exit(1) from None


@app.command("status")
def status() -> None:
    """Check installation and macOS approval without changing settings."""
    try:
        state = native.helper_status()
    except (
        NativeSetupError,
        OSError,
        ValueError,
        plistlib.InvalidFileException,
        subprocess.SubprocessError,
    ) as error:
        _failure(error)
    labels = {
        "not_installed": "The macOS helper is not installed.",
        "ready": "The macOS helper is ready.",
        "routing_active": "The macOS helper is ready; Gateway network routing is active.",
        "requires_approval": "Approve LightNow Gateway Helper with 'lightnow gateway helper approve'.",
        "not_registered": "The macOS helper is present but its background service is not registered.",
        "not_found": "macOS cannot find the registered helper.",
        "unknown": "macOS returned an unknown helper state.",
    }
    typer.echo(labels[state])


@app.command("install")
def install(
    app_path: Path = typer.Option(
        ...,
        "--app",
        exists=True,
        file_okay=False,
        help="Path to the notarized LightNow Gateway Helper app.",
    ),
) -> None:
    """Install the notarized helper and request macOS approval."""
    try:
        state = native.install_helper(app_path)
    except (
        NativeSetupError,
        OSError,
        ValueError,
        plistlib.InvalidFileException,
        subprocess.SubprocessError,
    ) as error:
        _failure(error)
    if state == "ready":
        typer.echo(
            "The macOS helper is ready. Start routing with 'lightnow gateway start --network-service Wi-Fi'."
        )
    elif state == "requires_approval":
        typer.echo(
            "macOS requires one-time approval. Run 'lightnow gateway helper approve' and allow LightNow Gateway Helper."
        )
    else:
        typer.echo(
            "The app was installed. Check its background service with 'lightnow gateway helper status'."
        )


@app.command("approve")
def approve() -> None:
    """Open Apple's approval screen; macOS handles the administrator confirmation."""
    try:
        native.open_approval()
    except (
        NativeSetupError,
        OSError,
        ValueError,
        plistlib.InvalidFileException,
        subprocess.SubprocessError,
    ) as error:
        _failure(error)
    typer.echo(
        "In Login Items & Extensions, allow LightNow Gateway Helper. Then run 'lightnow gateway helper status'."
    )


@app.command("remove")
def remove() -> None:
    """Unregister an idle helper. The signed app is retained."""
    try:
        native.remove_helper()
    except (
        NativeSetupError,
        OSError,
        ValueError,
        plistlib.InvalidFileException,
        subprocess.SubprocessError,
    ) as error:
        _failure(error)
    typer.echo(
        "The helper background service was removed. Its app and recovery journal are retained."
    )
