from __future__ import annotations
from contextlib import suppress
from typing import ClassVar, Iterable

from textual import events
from textual.binding import Binding, BindingType
from textual.content import Content
from textual.css.query import NoMatches
from textual.reactive import var
from textual.widgets import Markdown
from textual.widgets.markdown import MarkdownStream

from toad.menus import MenuItem
from toad.single_line import single_line

MAX_SUMMARY_LENGTH = 200


class AgentThought(Markdown, can_focus=True):
    """The agent's 'thoughts'."""

    HELP = """
## Agent thoughts

- **cursor keys** Scroll
- **click the title, or space on the selected block** Expand a finished thought
"""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("up", "scroll_up", "Scroll Up", show=False),
        Binding("down", "scroll_down", "Scroll Down", show=False),
        Binding("left", "scroll_left", "Scroll Left", show=False),
        Binding("right", "scroll_right", "Scroll Right", show=False),
        Binding("home", "scroll_home", "Scroll Home", show=False),
        Binding("end", "scroll_end", "Scroll End", show=False),
        Binding("pageup", "page_up", "Page Up", show=False),
        Binding("pagedown", "page_down", "Page Down", show=False),
        Binding("ctrl+pageup", "page_left", "Page Left", show=False),
        Binding("ctrl+pagedown", "page_right", "Page Right", show=False),
    ]

    ALLOW_MAXIMIZE = True
    BORDER_TITLE = "Thought"
    _stream: var[MarkdownStream | None] = var(None)
    finished: var[bool] = var(False)
    """Has the agent gone on to something else? Then it is shown as one line."""
    expanded: var[bool] = var(False)

    def __init__(self, markdown: str = "") -> None:
        super().__init__(markdown)
        self._text = markdown
        """All of the text, some of which may wait to be shown"""

    @property
    def is_collapsed(self) -> bool:
        return self.finished and not self.expanded

    @property
    def summary(self) -> str:
        """The first line with text."""
        for line in self._text.splitlines():
            if text := single_line(line).strip("#*_`>-| \t"):
                return text[:MAX_SUMMARY_LENGTH]
        return ""

    def _update_collapsed(self) -> None:
        self.set_class(self.is_collapsed, "-collapsed")
        title = Content("Thought")
        if self.finished:
            title = Content("▾ Thought" if self.expanded else "▸ Thought")
            if self.is_collapsed and (summary := self.summary):
                title = Content.assemble(title, "  ", Content(summary).stylize("not bold"))
        self.border_title = title
        # The stream layout keeps the place of a widget that does not ask for another,
        # so ask again when the styles have changed
        self.call_after_refresh(self.refresh, layout=True)

    def finish(self, keep_open: bool) -> None:
        """The agent has gone on to something else.

        Args:
            keep_open: Is there a reader, whose text must not move?
        """
        self.expanded = keep_open
        self.finished = True

    def watch_finished(self) -> None:
        self._update_collapsed()
        self._update_cursor()

    def watch_expanded(self) -> None:
        self._update_collapsed()
        self._update_cursor()

    def _update_cursor(self) -> None:
        from toad.widgets.conversation import Conversation

        with suppress(NoMatches):
            conversation = self.query_ancestor(Conversation)
            conversation.refresh_bindings()
            self.call_after_refresh(conversation.cursor.update_follow)

    def on_click(self, event: events.Click) -> None:
        # The title is the top border. A click on a block in the thought bubbles.
        if (
            self.finished
            and event.widget is self
            and event.y == 0
            and not self.screen.get_selected_text()
        ):
            event.stop()
            self.expanded = not self.expanded

    def can_expand(self) -> bool:
        return self.finished

    def expand_block(self) -> None:
        self.expanded = True

    def collapse_block(self) -> None:
        self.expanded = False

    def is_block_expanded(self) -> bool:
        return self.expanded

    def get_block_menu(self) -> Iterable[MenuItem]:
        yield from ()

    def get_block_content(self, destination: str) -> str | None:
        return self._text

    def watch_loading(self, loading: bool) -> None:
        self.set_class(loading, "-loading")

    @property
    def stream(self) -> MarkdownStream:
        if self._stream is None:
            self._stream = self.get_stream(self)
        return self._stream

    async def append_fragment(self, fragment: str) -> None:
        self.loading = False
        self._text += fragment
        await self.stream.write(fragment)
        # Only a maximized thought scrolls. An anchor is not set again, so the
        # user may scroll up.
        if not self.is_maximized:
            self.anchor(False)
        elif not self.is_anchored:
            self.anchor()
