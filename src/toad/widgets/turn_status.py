from __future__ import annotations

from time import monotonic

from textual.content import Content
from textual.reactive import reactive
from textual.visual import Visual
from textual.widgets import Static

from toad.single_line import single_line


def format_elapsed(seconds: float) -> str:
    """Format the time a turn has taken, such as `1m 05s`."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    return f"{minutes}m {seconds:02}s" if minutes else f"{seconds}s"


class TurnStatus(Static):
    """What the agent is doing, and for how long, while it has the turn."""

    ALLOW_SELECT = False
    DEFAULT_CSS = """
    TurnStatus {
        display: none;
        height: 1;
        width: 1fr;
        padding: 0 2;
        color: $text-muted;
        text-wrap: nowrap;
        &.-visible {
            display: block;
        }
    }
    """

    stopping: reactive[bool] = reactive(False)
    """Has the user stopped the turn?"""
    asking: reactive[bool] = reactive(False)
    """Does the agent wait for an answer? Escape in the request goes to the prompt."""

    def __init__(self) -> None:
        super().__init__()
        self._started: float | None = None
        self._tools: dict[str, tuple[bool, str]] = {}
        """Has it started, and its title, for tools with no result, by id of the call"""

    def start(self) -> None:
        """The agent's turn started."""
        self._started = monotonic()
        self._tools.clear()
        self.stopping = False
        self.auto_refresh = 1.0
        self.refresh()

    def stop(self) -> None:
        """The agent's turn ended."""
        self._started = None
        self._tools.clear()
        self.auto_refresh = None

    def update_tool(self, tool_id: str, title: object, status: object) -> None:
        """Update a tool call.

        Args:
            tool_id: ID of the call.
            title: Title from the agent.
            status: Status from the agent, which may be missing.
        """
        if status in (None, "pending", "in_progress"):
            started = status == "in_progress"
            if started != self._tools.get(tool_id, (started,))[0]:
                # In the order the tools started
                del self._tools[tool_id]
            self._tools[tool_id] = (started, single_line(title or "").strip())
        else:
            self._tools.pop(tool_id, None)
        self.refresh()

    @property
    def tool_title(self) -> str:
        """Title of the last tool that is running, or else of the last that will."""
        tools = [tool for tool in self._tools.values() if tool[1]]
        # The sort is stable
        tools.sort(key=lambda tool: tool[0])
        return tools[-1][1] if tools else ""

    def render(self) -> Visual:
        if self._started is None:
            return Content()
        elapsed = format_elapsed(monotonic() - self._started)
        if self.stopping:
            title, hint = "Stopping", elapsed
        elif self.asking:
            title, hint = "Waiting for your answer", elapsed
        else:
            title = self.tool_title or "Working"
            hint = f"{elapsed} · esc to stop"
        room = self.content_size.width - Content(hint).cell_length - 2
        return Content.assemble(
            Content(title).truncate(max(room, 0), ellipsis=True), "  ", (hint, "dim")
        )
