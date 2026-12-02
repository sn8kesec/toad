from __future__ import annotations

from typing import Iterable

from textual import events
from textual.content import Content
from textual.message import Message
from textual.widgets import Static

from toad.menus import MenuItem
from toad.turn_changes import TurnChanges


class ChangesRow(Static):
    """What the edits of a turn changed, which opens a review of them."""

    DEFAULT_CLASSES = "block"
    ALLOW_SELECT = False
    DEFAULT_CSS = """
    ChangesRow {
        height: 1;
        margin: 1 1 0 1;
        padding: 0 0 0 1;
        color: $text-muted;
        text-wrap: nowrap;
        pointer: pointer;
        &:hover {
            background: $panel;
        }
    }
    """

    class Open(Message):
        """Open the review of the changes."""

        def __init__(self, changes: TurnChanges) -> None:
            self.changes = changes
            super().__init__()

    def __init__(self, changes: TurnChanges) -> None:
        self.changes = changes
        count = changes.file_count
        text = Content(f"Changed {count} file{'' if count == 1 else 's'}")
        if (counts := changes.counts) is not None:
            text = Content.assemble(
                text,
                " ",
                (f"+{counts[0]}", "$text-success"),
                " ",
                (f"−{counts[1]}", "$text-error"),
            )
        text = Content.assemble(text, ("  ctrl+t to review", "dim"))
        super().__init__(text)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Open(self.changes))

    def get_block_menu(self) -> Iterable[MenuItem]:
        yield from ()

    def get_block_content(self, destination: str) -> str | None:
        return "\n".join(dict.fromkeys(change.path for change in self.changes.files))
