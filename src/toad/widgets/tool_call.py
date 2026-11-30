import re  # re2 doesn't have MULTILINE
from contextlib import suppress
from dataclasses import replace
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
from textual.style import Style
from textual.visual import RenderOptions, Visual
from textual.widget import AwaitMount
from textual import containers
from textual.widgets import Static, Markdown

from toad.app import ToadApp
from toad.acp import protocol
from toad.menus import MenuItem
from toad.pill import pill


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

    def __init__(self, title: Content, status: Content) -> None:
        self.title = title
        self.status = status

    @property
    def plain(self) -> str:
        return f"{self.title.plain} {self.status.plain}".rstrip()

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


class ToolCall(containers.VerticalGroup):
    DEFAULT_CLASSES = "block"

    app = getters.app(ToadApp)
    has_content: var[bool] = var(False, toggle_class="-has-content")
    expanded: var[bool] = var(False, toggle_class="-expanded")
    tool_call: var[protocol.ToolCall | None] = var(None)

    def __init__(
        self,
        tool_call: protocol.ToolCall,
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        self._auto_expanding = False
        self._manual_expand = False
        self.abandoned = False
        """Did the turn end with no result, so that none will come?"""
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
        await self.recompose()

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
        tool_call = self.tool_call
        assert tool_call is not None
        content: list[protocol.ToolCallContent] = tool_call.get("content", None) or []

        self.set_class(tool_call.get("status") == "failed", "-failed")
        self.set_class(tool_call.get("status") == "completed", "-completed")

        self.has_content = self._has_renderable_content(content)

        # Expand first, so the header is composed with the right icon
        self.check_expand()

        yield ToolCallHeader(self.tool_call_header_content, markup=False).with_tooltip(
            "Expand to see full title"
        )
        with containers.VerticalGroup(id="tool-content"):
            if self.expanded:
                yield from self._compose_content(content)

    def on_mount(self) -> None:
        self.check_expand()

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
        elif tool_call_expand != "never" and status is not None:
            should_expand = (
                (tool_call_expand == "success" and status == "completed")
                or (tool_call_expand == "fail" and status == "failed")
                or (tool_call_expand == "both" and status in ("completed", "failed"))
            )
            self._set_auto_expanded(should_expand)

    @property
    def tool_call_header_content(self) -> StatusRow:
        tool_call = self.tool_call
        assert tool_call is not None
        _kind = tool_call.get("kind", "tool")
        title = tool_call.get("title", "title")
        status = tool_call.get("status", "pending")

        expand_icon = Content.styled(
            "▾ " if self.expanded else "▸ ",
            "" if self.has_content else "$foreground 30%",
        )

        match status:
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

        return StatusRow(Content.assemble(expand_icon, title), status_content)

    def watch_expanded(self, expanded: bool) -> None:
        try:
            self.query_one(ToolCallHeader).update(self.tool_call_header_content)
        except NoMatches:
            pass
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
