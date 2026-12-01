import re  # re2 doesn't have MULTILINE
from contextlib import suppress
from dataclasses import replace
from time import monotonic
from typing import Iterable
from rich.text import Text

from textual import on
from textual import events
from textual.app import ComposeResult
from textual import getters

from textual.content import Content
from textual.reactive import reactive, var
from textual.css.query import NoMatches
from textual.css.styles import RulesMap
from textual.strip import Strip
from textual.timer import Timer
from textual.style import Style
from textual.visual import RenderOptions, Visual
from textual.widget import AwaitMount
from textual import containers
from textual.widgets import Static, Markdown

from toad.app import ToadApp
from toad.acp import protocol
from toad.menus import MenuItem
from toad.pill import pill
from toad.single_line import single_line
from toad.tool_rows import (
    diff_counts,
    format_duration,
    output_lines,
    relative_title,
    tail,
)


class TextContent(Static):
    DEFAULT_CSS = """
    TextContent 
    {
        height: auto;
    }
    """


class MarkdownContent(Markdown):
    pass


class ToolCallItem(containers.HorizontalGroup):
    def compose(self) -> ComposeResult:
        yield Static(classes="icon")


class ToolCallDiff(Static):
    DEFAULT_CSS = """
    ToolCallDiff {
        height: auto;
    }
    """


class StatusRow(Visual):
    """A title with a status at the right edge, which is never cut off."""

    DETAIL_MIN_WIDTH = 40
    """A narrower row has no details."""

    def __init__(
        self, title: Content, status: Content, detail: Content | None = None
    ) -> None:
        self.title = title
        self._status = status
        self._detail = detail or Content()
        self.status = status

    def _fit(self, width: int) -> None:
        """Choose the status for a row of the given width."""
        if self._detail and width >= self.DETAIL_MIN_WIDTH:
            self.status = Content.assemble(
                self._detail, " " if self._status else "", self._status
            )
        else:
            self.status = self._status

    @property
    def plain(self) -> str:
        parts = (self.title.plain, self._detail.plain, self._status.plain)
        return " ".join(part for part in parts if part).rstrip()

    def _is_narrow(self, width: int) -> bool:
        """Is there no room for a title beside the status?"""
        return bool(self.status) and width <= self.status.cell_length + 1

    def _title_width(self, width: int) -> int:
        if not self.status:
            return width
        return width - self.status.cell_length - 1

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        rich_style = style.rich_style
        self._fit(width)
        if self._is_narrow(width):
            if height == 0:
                return []
            status = self.status
            if width < status.cell_length:
                status = Content(status.plain.strip())
            strips = status.render_strips(
                width, 1, style, replace(options, rules={})
            )
            if options.rules.get("text_wrap") != "nowrap":
                remaining = None if height is None else height - 1
                strips += self.title.render_strips(width, remaining, style, options)
            return [line.adjust_cell_length(width, rich_style) for line in strips]
        title_width = self._title_width(width)
        strips = self.title.render_strips(title_width, height, style, options)
        if not self.status or not strips:
            return strips
        status = self.status.render_strips(
            self.status.cell_length, 1, style, options
        )
        first, *rest = strips
        first = Strip.join([first.adjust_cell_length(title_width + 1, rich_style), *status])
        return [line.adjust_cell_length(width, rich_style) for line in (first, *rest)]

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return container_width

    def get_height(self, rules: RulesMap, width: int) -> int:
        self._fit(width)
        if self._is_narrow(width):
            if rules.get("text_wrap") == "nowrap":
                return 1
            return 1 + self.title.get_height(rules, width)
        return self.title.get_height(rules, self._title_width(width))


class ToolCallHeader(Static):
    ALLOW_SELECT = False
    DEFAULT_CSS = """
    ToolCallHeader {
        width: 1fr;
        &:hover {
            background: $panel;
        }
    }
    """


class ToolCallTail(Static):
    """The last lines of output of a command that is running."""

    ALLOW_SELECT = False
    DEFAULT_CSS = """
    ToolCallTail {
        height: auto;
        padding: 0 0 0 2;
        color: $text-muted;
        text-wrap: nowrap;
        text-overflow: ellipsis;
        display: none;
        &.-visible {
            display: block;
        }
    }
    """


class ToolCall(containers.VerticalGroup):
    DEFAULT_CLASSES = "block"

    app = getters.app(ToadApp)
    has_content: var[bool] = var(False, toggle_class="-has-content")
    expanded: var[bool] = var(False, toggle_class="-expanded")
    tool_call: var[protocol.ToolCall | None] = var(None)
    abandoned: var[bool] = var(False)
    """Did the turn end with no result, so that none will come?"""

    def __init__(
        self,
        tool_call: protocol.ToolCall,
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        self._auto_expanding = False
        self._manual_expand = False
        self._started: float | None = None
        self._duration: float | None = None
        self._timer: Timer | None = None
        self._composed_content: list[protocol.ToolCallContent] = []
        self._counts: tuple[int, int] | None = None
        """Lines that the diffs add and remove"""
        self.set_reactive(ToolCall.tool_call, tool_call)
        super().__init__(id=id, classes=classes)

    def validate_expanded(self, expanded: bool) -> bool:
        if not self._auto_expanding:
            self._manual_expand = True
        return expanded

    def _set_auto_expanded(self, expanded: bool) -> None:
        self._auto_expanding = True
        try:
            self.expanded = expanded
        finally:
            self._auto_expanding = False

    async def update_tool_call(self, tool_call: protocol.ToolCall) -> None:
        """Update the tool call and recompose the widget.

        Args:
            tool_call: New Tool call data.
        """
        self.tool_call = tool_call
        if self.is_mounted and self._content == self._composed_content:
            # What is shown of the content stays as it is
            self._update_status()
            self.check_expand()
            self._update_time()
            self._update_header()
            with suppress(NoMatches):
                self._update_tail(self.query_one(ToolCallTail))
        else:
            await self.recompose()

    @property
    def _content(self) -> list[protocol.ToolCallContent]:
        return (self.tool_call or {}).get("content", None) or []

    def _update_status(self) -> None:
        status = (self.tool_call or {}).get("status")
        self.set_class(status == "failed", "-failed")
        self.set_class(status == "completed", "-completed")

    def get_block_menu(self) -> Iterable[MenuItem]:
        if self.expanded:
            yield MenuItem("Collapse", "block.collapse", "x")
        else:
            yield MenuItem("Expand", "block.expand", "x")

    def action_collapse(self) -> None:
        self.expanded = False

    def action_expand(self) -> None:
        self.expanded = True

    def get_block_content(self, destination: str) -> str | None:
        return None

    def can_expand(self) -> bool:
        return self.has_content

    def expand_block(self) -> None:
        self.expanded = True

    def collapse_block(self) -> None:
        self.expanded = False

    def is_block_expanded(self) -> bool:
        return self.expanded

    def _has_renderable_content(
        self, tool_call_content: list[protocol.ToolCallContent]
    ) -> bool:
        for content in tool_call_content:
            match content:
                case {"type": "content", "content": {"type": "text", "text": str()}}:
                    return True
                case {"type": "diff", "path": _, "newText": _}:
                    return True
        return False

    def compose(self) -> ComposeResult:
        content = self._composed_content = self._content
        self._counts = self._count_lines()
        self._update_status()

        self.has_content = self._has_renderable_content(content)

        # Expand first, so the header is composed with the right icon
        self.check_expand()
        self._update_time()

        yield ToolCallHeader(self.tool_call_header_content, markup=False).with_tooltip(
            "Expand to see full title"
        )
        yield self._update_tail(ToolCallTail(markup=False))
        with containers.VerticalGroup(id="tool-content"):
            if self.expanded:
                yield from self._compose_content(content)

    def on_mount(self) -> None:
        self.check_expand()
        self._timer = self.set_interval(1.0, self._tick, pause=True)
        self._update_time()

    @property
    def _is_command(self) -> bool:
        return self.tool_call is not None and self.tool_call.get("kind") == "execute"

    @property
    def _is_running(self) -> bool:
        return (
            self.tool_call is not None
            and self.tool_call.get("status") == "in_progress"
            and not self.abandoned
        )

    @property
    def _output(self) -> list[str]:
        """Lines of text that the tool gave."""
        lines: list[str] = []
        for content in self._content:
            match content:
                case {"type": "content", "content": {"type": "text", "text": str(text)}}:
                    lines += output_lines(text)
        return lines

    def _update_time(self) -> None:
        """Follow the time that a command runs."""
        running = self._is_command and self._is_running
        has_result = (self.tool_call or {}).get("status") in ("completed", "failed")
        if self._is_replayed or (self.abandoned and not has_result):
            # It is not known how long it took
            self._started = self._duration = None
        elif running and (self._started is None or self._duration is not None):
            self._started = monotonic() - (self._duration or 0)
            self._duration = None
        elif not running and self._started is not None and self._duration is None:
            self._duration = monotonic() - self._started
        if self._timer is not None:
            if running:
                self._timer.resume()
            else:
                self._timer.pause()

    @property
    def _is_replayed(self) -> bool:
        """Is this call from an earlier session, which is being loaded?"""
        from toad.widgets.conversation import Conversation

        if self.is_attached:
            with suppress(NoMatches):
                return not self.query_ancestor(Conversation).agent_ready
        return False

    def _tick(self) -> None:
        # A title that wraps may need another line
        self._update_header(layout=self.has_class("-full-title"))

    def _update_header(self, layout: bool = True) -> None:
        with suppress(NoMatches):
            self.query_one(ToolCallHeader).update(
                self.tool_call_header_content, layout=layout
            )

    def _update_tail(self, widget: ToolCallTail) -> ToolCallTail:
        show = self._is_command and self._is_running and not self.expanded
        lines = tail(self._output) if show else []
        widget.update(Content("\n".join(lines)))
        widget.set_class(bool(lines), "-visible")
        return widget

    def watch_abandoned(self) -> None:
        self._update_time()
        self._update_header()
        with suppress(NoMatches):
            self._update_tail(self.query_one(ToolCallTail))

    def check_expand(self) -> None:
        """Check if the tool call should auto-expand."""
        if self._manual_expand or not self.has_content:
            return
        tool_call = self.tool_call
        assert tool_call is not None
        if tool_call.get("kind", "") == "read":
            # Don't auto expand reads, as it can generate a lot of noise
            return
        tool_call_expand = self.app.settings.get("tools.expand", str, expand=False)
        status = tool_call.get("status")
        if tool_call_expand == "always":
            self._set_auto_expanded(True)
        elif tool_call_expand == "edits":
            self._set_auto_expanded(self._is_edit or status == "failed")
        elif tool_call_expand != "never" and status is not None:
            should_expand = (
                (tool_call_expand == "success" and status == "completed")
                or (tool_call_expand == "fail" and status == "failed")
                or (tool_call_expand == "both" and status in ("completed", "failed"))
            )
            self._set_auto_expanded(should_expand)

    @property
    def _diffs(self) -> Iterable[tuple[str, str]]:
        """Text of files before and after the call."""
        for content in self._content:
            match content:
                case {"type": "diff", "path": _, "newText": str(new_text)}:
                    old_text = content.get("oldText")
                    yield (old_text if isinstance(old_text, str) else "", new_text)

    @property
    def _is_edit(self) -> bool:
        return any(True for _ in self._diffs)

    @property
    def _row_title(self) -> str:
        from toad.widgets.conversation import Conversation

        tool_call = self.tool_call
        assert tool_call is not None
        title = str(tool_call.get("title", "title"))
        # A command is shown as it runs
        if not self._is_command and self.is_attached:
            with suppress(NoMatches):
                project_path = self.query_ancestor(Conversation).project_path
                title = relative_title(title, project_path)
        if self.has_class("-full-title"):
            return "\n".join(single_line(line) for line in title.split("\n"))
        return single_line(title)

    def _count_lines(self) -> tuple[int, int] | None:
        added = removed = 0
        for diff in self._diffs:
            if (counts := diff_counts(*diff)) is None:
                return None
            added += counts[0]
            removed += counts[1]
        return added, removed

    @property
    def _row_detail(self) -> Content:
        """Numbers beside the status."""
        parts: list[Content] = []
        if self._is_edit and self._counts is not None:
            added, removed = self._counts
            parts += [
                Content.styled(f"+{added}", "$text-success"),
                Content.styled(f"−{removed}", "$text-error"),
            ]
        if self._is_command and self._started is not None:
            seconds = (
                monotonic() - self._started
                if self._duration is None
                else self._duration
            )
            if seconds >= 1:
                parts.append(Content.styled(format_duration(seconds), "dim"))
        if (
            self._is_command
            and not self._is_running
            and not self.expanded
            and (count := len(self._output))
        ):
            unit = "line" if count == 1 else "lines"
            parts.append(Content.styled(f"+{count} {unit}", "dim"))
        return Content(" ").join(parts)

    @property
    def tool_call_header_content(self) -> StatusRow:
        tool_call = self.tool_call
        assert tool_call is not None
        title = self._row_title
        status = tool_call.get("status") or "pending"

        expand_icon = Content.styled(
            "▾ " if self.expanded else "▸ ",
            "" if self.has_content else "$foreground 30%",
        )

        match status:
            case "pending" | "in_progress" if self.abandoned:
                status_content = Content.styled("–", "dim")
            case "pending":
                status_content = Content("○")
            case "in_progress":
                status_content = Content("●")
            case "failed":
                status_content = pill("failed", "$error-muted", "$error")
            case "completed":
                status_content = Content.styled("✓", "$text-success")
            case _:
                status_content = Content()

        return StatusRow(
            Content.assemble(expand_icon, title), status_content, self._row_detail
        )

    def watch_expanded(self, expanded: bool) -> None:
        # A row that Toad expanded keeps to a line
        self.set_class(expanded and self._manual_expand, "-full-title")
        self._update_header()
        with suppress(NoMatches):
            self._update_tail(self.query_one(ToolCallTail))
        if expanded:
            try:
                tool_content = self.query_one("#tool-content", containers.VerticalGroup)
            except NoMatches:
                pass
            else:
                if not tool_content.children:
                    tool_call = self.tool_call
                    content: list[protocol.ToolCallContent] = (
                        (tool_call.get("content", None) or [])
                        if tool_call is not None
                        else []
                    )
                    if widgets := list(self._compose_content(content)):
                        mounted = tool_content.mount(*widgets)
                        self.call_later(self._update_cursor_after, mounted)
        from toad.widgets.conversation import Conversation

        try:
            conversation = self.query_ancestor(Conversation)
        except NoMatches:
            pass
        else:
            self.call_after_refresh(conversation.cursor.update_follow)

    async def _update_cursor_after(self, mounted: AwaitMount) -> None:
        """Fit the block cursor to content that was mounted by expanding."""
        from toad.widgets.conversation import Conversation

        await mounted
        with suppress(NoMatches):
            conversation = self.query_ancestor(Conversation)
            self.call_after_refresh(conversation.cursor.update_follow)

    @on(events.Click, "ToolCallHeader")
    def on_click_tool_call_header(self, event: events.Click) -> None:
        event.stop()
        if self.has_content:
            self.expanded = not self.expanded
        else:
            self.app.bell()

    def _compose_content(
        self, tool_call_content: list[protocol.ToolCallContent]
    ) -> ComposeResult:
        def compose_content_block(
            content_block: protocol.ContentBlock,
        ) -> ComposeResult:
            match content_block:
                # TODO: This may need updating
                # Docs claim this should be "plain" text
                # However, I have seen simple text, text with ansi escape sequences, and Markdown returned
                # I think this is a flaw in the spec.
                # For now I will attempt a heuristic to guess what the content actually contains
                # https://agentclientprotocol.com/protocol/schema#param-text
                case {"type": "text", "text": text}:
                    assert isinstance(text, str)
                    if "\x1b" in text:
                        parsed_ansi_text = Text.from_ansi(text)
                        yield TextContent(Content.from_rich_text(parsed_ansi_text))
                    elif "```" in text or re.search(
                        r"^#{1,6}\s.*$", text, re.MULTILINE
                    ):
                        yield MarkdownContent(text)
                    else:
                        yield TextContent(text, markup=False)

        for content in tool_call_content:
            match content:
                case {"type": "content", "content": sub_content}:
                    yield from compose_content_block(sub_content)
                case {
                    "type": "diff",
                    "path": path,
                    "newText": new_text,
                }:
                    from toad.widgets.diff_view import make_diff

                    old_text = content.get("oldText")

                    yield (diff_view := make_diff(path, path, old_text, new_text))

                    if isinstance(self.app, ToadApp):
                        diff_view_setting = self.app.settings.get("diff.view", str)
                        diff_view.split = diff_view_setting == "split"
                        diff_view.auto_split = diff_view_setting == "auto"

                case {"type": "terminal", "terminalId": terminal_id}:
                    pass


if __name__ == "__main__":
    from textual.app import App, ComposeResult

    TOOL_CALL_READ: protocol.ToolCall = {
        "sessionUpdate": "tool_call",
        "toolCallId": "write_file-1759480341499",
        "status": "completed",
        "title": "Foo",
        "content": [
            {
                "type": "diff",
                "path": "fib.py",
                "oldText": "",
                "newText": 'def fibonacci(n):\n    """Generates the Fibonacci sequence up to n terms."""\n    a, b = 0, 1\n    for _ in range(n):\n        yield a\n        a, b = b, a + b\n\nif __name__ == "__main__":\n    for number in fibonacci(10):\n        print(number)\n',
            }
        ],
    }

    TOOL_CALL_CONTENT: protocol.ToolCall = {
        "sessionUpdate": "tool_call",
        "toolCallId": "run_shell_command-1759480356886",
        "status": "completed",
        "title": "Bar",
        "content": [
            {
                "type": "content",
                "content": {
                    "type": "text",
                    "text": "0\n1\n1\n2\n3\n5\n8\n13\n21\n34",
                },
            }
        ],
    }

    TOOL_CALL_EMPTY: protocol.ToolCall = {
        "sessionUpdate": "tool_call",
        "toolCallId": "run_shell_command-1759480356886",
        "status": "completed",
        "title": "Bar",
        "content": [],
    }

    class ToolApp(App):
        def on_mount(self) -> None:
            self.theme = "dracula"

        def compose(self) -> ComposeResult:
            yield ToolCall(TOOL_CALL_READ)
            yield ToolCall(TOOL_CALL_CONTENT)
            yield ToolCall(TOOL_CALL_EMPTY)

    ToolApp().run()
