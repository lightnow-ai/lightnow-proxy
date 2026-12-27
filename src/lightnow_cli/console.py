"""Shared Rich presentation for copyable commands."""

from rich.console import Console
from rich.table import Table
from rich.text import Text


def command_hints(console: Console, *steps: tuple[str, str]) -> None:
    """Highlight executable commands; Rich handles terminal and NO_COLOR support."""
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column()
    for command, description in steps:
        table.add_row(Text(command, style="bold cyan"), Text(description))
    console.print()
    console.print("Next", style="bold")
    console.print(table)
