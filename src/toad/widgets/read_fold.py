from __future__ import annotations

from contextlib import suppress
from typing import Iterable

from textual import events
from textual.content import Content
from textual.css.query import NoMatches
from textual.reactive import var
from textual.widgets import Static

from toad.menus import MenuItem
from toad.pill import pill
from toad.widgets.tool_call import StatusRow, ToolCall

MIN_READS = 3
"""Reads in a row that are folded into one"""


def is_read(widget: object) -> bool:
    return (
        isinstance(widget, ToolCall)
        and widget.tool_call is not None
        and widget.tool_call.get("kind") == "read"
    )


class ReadFold(Static):
    """One row for reads in a row, which expands to show them."""

    DEFAULT_CLASSES = "block"
    ALLOW_SELECT = False
    DEFAULT_CSS = """
    ReadFold {
        height: 1;
        margin: 0 1 0 1;
        # Where the text of a tool call starts
        padding: 0 0 0 1;
        color: $ui-muted;
        text-wrap: nowrap;
        pointer: pointer;
        &:hover {
            background: $panel;
        }
    }
    """

    expanded: var[bool] = var(False)

    def __init__(self) -> None:
        super().__init__()
        self.members: list[ToolCall] = []

    def add(self, calls: Iterable[ToolCall]) -> None:
        for call in calls:
            if call not in self.members:
                self.members.append(call)
        self.update_members()

    def update_members(self) -> None:
        """Show or hide the reads, and count them. The cursor stays on its block."""
        from toad.widgets.conversation import Conversation

        conversation: Conversation | None = None
        with suppress(NoMatches):
            conversation = self.query_ancestor(Conversation)
        cursor_block = None if conversation is None else conversation.cursor_block
        self.members = [call for call in self.members if call.is_attached]
        for call in self.members:
            failed = (call.tool_call or {}).get("status") == "failed"
            call.display = self.expanded or failed
        self.update(self._get_row())
        if conversation is not None:
            conversation.keep_cursor_block(cursor_block, self)

    def _get_row(self) -> StatusRow:
        statuses = [
            (call.tool_call or {}).get("status") or "pending" for call in self.members
        ]
        unfinished = [
            call
            for call, status in zip(self.members, statuses)
            if status in ("pending", "in_progress")
        ]
        if any(not call.abandoned for call in unfinished):
            mark = Content("●")
        elif unfinished:
            mark = Content.styled("–", "dim")
        elif "failed" in statuses:
            mark = pill("failed", "$error-muted", "$error")
        else:
            mark = Content.styled("✓", "$text-success")
        icon = "▾ " if self.expanded else "▸ "
        count = len(self.members)
        title = Content(f"{icon}Read {count} file{'' if count == 1 else 's'}")
        if failed := statuses.count("failed"):
            title = Content.assemble(title, (f", {failed} failed", "$text-error"))
        return StatusRow(title, mark)

    def watch_expanded(self) -> None:
        self.update_members()
        from toad.widgets.conversation import Conversation

        with suppress(NoMatches):
            conversation = self.query_ancestor(Conversation)
            conversation.refresh_bindings()
            self.call_after_refresh(conversation.cursor.update_follow)

    def on_unmount(self) -> None:
        # Pruning can keep a read that runs, which is shown on its own
        for call in self.members:
            call.display = True

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.expanded = not self.expanded

    def can_expand(self) -> bool:
        return True

    def expand_block(self) -> None:
        self.expanded = True

    def collapse_block(self) -> None:
        self.expanded = False

    def is_block_expanded(self) -> bool:
        return self.expanded

    def get_block_menu(self) -> Iterable[MenuItem]:
        yield from ()

    def get_block_content(self, destination: str) -> str | None:
        return "\n".join(
            f"{(call.tool_call or {}).get('title', '')} "
            f"({(call.tool_call or {}).get('status') or 'pending'})"
            for call in self.members
        )
