from __future__ import annotations

from textual import events
from textual.message import Message
from textual.reactive import var
from textual.widgets import Static


class NewOutput(Static):
    """Shows that there is output below what the user is reading."""

    ALLOW_SELECT = False
    DEFAULT_CSS = """
    NewOutput {
        display: none;
        height: 1;
        width: 1fr;
        text-align: center;
        color: $text-primary;
        background: $primary 10%;
        &:hover {
            background: $primary 20%;
        }
        &.-visible {
            display: block;
        }
    }
    """

    class Clicked(Message):
        """The user wants to see the new output."""

    count: var[int] = var(0, init=False)
    """Number of blocks added since the user scrolled up."""

    def output_added(self, blocks: int) -> None:
        """Show that output was added.

        Args:
            blocks: Number of new blocks, or 0 if a block has grown.
        """
        self.count += blocks
        self.update(f"↓ {self.count} new" if self.count else "↓ new output")
        self.add_class("-visible")

    def clear(self) -> None:
        """Hide, as the user is at the end."""
        if self.has_class("-visible"):
            self.count = 0
            self.remove_class("-visible")

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Clicked())
