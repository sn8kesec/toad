from datetime import datetime, timezone
import json
import os.path
import re
import unicodedata
from typing import NamedTuple

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual import getters
from textual import widgets
from textual import containers

from toad.db import DB, Session
from toad.screens.base import ToadModal
from toad.single_line import single_line

COLUMNS = ["Agent", "Session", "Created", "Last Used", "Path"]
MAX_AGENT_WIDTH = 20
MIN_AGENT_WIDTH = 8
MIN_FLEXIBLE_WIDTH = 12
"""Minimum width of the Session and Path columns."""
FULL_TIME_WIDTH = 48
"""Minimum space for Session and Path when times are shown in full."""


class SessionRow(NamedTuple):
    """Text for a session, before it is shortened to fit."""

    agent: str
    title: str
    created_at: str
    last_used: str
    path: str


def shorten(text: str, width: int) -> str:
    """Shorten text at the end to fit within a number of cells."""
    if cell_len(text) <= width:
        return text
    return set_cell_size(text, max(0, width - 1)).rstrip() + "…"


def shorten_path(path: str, width: int) -> str:
    """Shorten text at the start to fit, as the end of a path tells it apart."""
    if cell_len(path) <= width:
        return path
    available = width - 1
    start = len(path)
    while start and (available := available - cell_len(path[start - 1])) >= 0:
        start -= 1
    # Don't start with part of a character
    while start < len(path) and (
        unicodedata.combining(path[start]) or path[start] in "\u200d\ufe0e\ufe0f"
    ):
        start += 1
    return f"…{path[start:]}"


def shorten_middle(text: str, width: int) -> str:
    """Shorten text in the middle to fit, keeping both ends."""
    if cell_len(text) <= width:
        return text
    end = shorten_path(text, width // 2)
    return set_cell_size(text, width - cell_len(end)).rstrip() + end


class SessionResumeModal(ToadModal[Session]):
    """Dialog to select a session to resume."""

    CSS_PATH = "session_resume_modal.tcss"

    BINDINGS = [("escape", "dismiss", "Dismiss")]

    session_table = getters.query_one("#sessions", widgets.DataTable)

    def __init__(self) -> None:
        super().__init__()
        self._rows: dict[str, SessionRow] = {}
        self._highlighted: str | None = None

    def compose(self) -> ComposeResult:
        with containers.VerticalGroup(id="container"):
            yield widgets.Label("Resume a session", id="title")
            yield widgets.Static(
                "Warning: not all ACP agents currently support resume",
                classes="warning",
            )
            yield widgets.DataTable(id="sessions", cursor_type="row")
            with containers.VerticalGroup(id="session-detail"):
                yield widgets.Static(id="session-title", markup=False)
                yield widgets.Static(id="session-path", markup=False)
            with containers.HorizontalGroup(id="buttons"):
                yield widgets.Button(
                    "Resume", id="resume", variant="primary", disabled=True
                )
                yield widgets.Button("Cancel", id="cancel")

    @classmethod
    def friendly_time_ago(cls, iso_timestamp: str) -> str:
        """
        Convert ISO timestamp to friendly time description.

        Args:
            iso_timestamp: ISO format timestamp string (e.g., '2024-01-30T15:30:00+00:00')

        Returns:
            - "just now" if < 1 minute ago
            - "X minute(s) ago" if < 1 hour ago
            - "X hour(s) ago" if < 24 hours ago
            - Local datetime string if >= 24 hours ago (format: 'YYYY-MM-DD HH:MM AM/PM')

        Examples:
            >>> friendly_time_ago('2024-01-30T15:30:00+00:00')  # 30 seconds ago
            'just now'
            >>> friendly_time_ago('2024-01-30T15:00:00+00:00')  # 5 minutes ago
            '5 minutes ago'
            >>> friendly_time_ago('2024-01-30T13:00:00+00:00')  # 3 hours ago
            '3 hours ago'
            >>> friendly_time_ago('2024-01-28T15:30:00+00:00')  # 2 days ago
            '2024-01-28 10:30 AM'  # (in local time)
        """
        # Parse the timestamp
        past_dt = datetime.fromisoformat(iso_timestamp)

        # Get current time in appropriate timezone
        if past_dt.tzinfo is not None:
            # Timezone-aware: use UTC for comparison
            now = datetime.now(timezone.utc)
        else:
            # Naive datetime: use naive now
            now = datetime.now()

        # Calculate time difference
        diff = now - past_dt
        total_seconds = diff.total_seconds()

        # Less than 1 minute
        if total_seconds < 60:
            return "just now"

        # Less than 1 hour (3600 seconds)
        if total_seconds < 3600:
            minutes = int(total_seconds // 60)
            return f"{minutes} minute{'s' if minutes != 1 else ''} ago"

        # Less than 24 hours (86400 seconds)
        if total_seconds < 86400:
            hours = int(total_seconds // 3600)
            return f"{hours} hour{'s' if hours != 1 else ''} ago"

        # 24 hours or more - return as local time
        if past_dt.tzinfo is not None:
            local_dt = past_dt.astimezone()  # Convert to local timezone
        else:
            local_dt = past_dt  # Already naive, assume local

        return local_dt.strftime("%c")

    @classmethod
    def compact_time_ago(cls, iso_timestamp: str) -> str:
        """Like `friendly_time_ago`, in at most 10 cells."""
        friendly = cls.friendly_time_ago(iso_timestamp)
        if match := re.fullmatch(r"(\d+) (minute|hour)s? ago", friendly):
            count, unit = match.groups()
            return f"{count}{unit[0]} ago"
        if friendly == "just now":
            return friendly
        past_dt = datetime.fromisoformat(iso_timestamp)
        if past_dt.tzinfo is not None:
            past_dt = past_dt.astimezone()
        return past_dt.strftime("%Y-%m-%d")

    async def on_mount(self) -> None:
        table = self.session_table
        for column in COLUMNS:
            # Explicit widths, as `_fit_columns` shares out the available space
            table.add_column(column, key=column, width=cell_len(column))
        db = DB()
        sessions = await db.session_get_recent()
        if sessions is None:
            return

        home = os.path.expanduser("~")
        for session in sessions:
            cwd = ""
            if meta_json := session["meta_json"]:
                try:
                    cwd = json.loads(meta_json).get("cwd", None)
                except Exception:
                    pass

            row_key = str(session["id"])
            path = single_line(cwd or "")
            if path == home or path.startswith(f"{home}/"):
                path = f"~{path[len(home) :]}"
            self._rows[row_key] = SessionRow(
                single_line(session["agent"]),
                single_line(session["title"]),
                session["created_at"],
                session["last_used"],
                path,
            )
            table.add_row(*(Text() for _ in COLUMNS), key=row_key)
        self.call_after_refresh(self._fit_columns)

    def on_resize(self, event: events.Resize) -> None:
        self.call_after_refresh(self._fit_columns)

    def _fit_columns(self) -> None:
        """Share the width of the table between columns, and shorten text to fit."""
        table = self.session_table
        available = table.scrollable_content_region.width
        if not self._rows or not available or not self.is_mounted:
            return
        available -= 2 * table.cell_padding * len(COLUMNS)

        rows = self._rows
        agents = {key: shorten(row.agent, MAX_AGENT_WIDTH) for key, row in rows.items()}

        for get_time in (self.friendly_time_ago, self.compact_time_ago):
            created = {key: get_time(row.created_at) for key, row in rows.items()}
            last_used = {key: get_time(row.last_used) for key, row in rows.items()}
            fixed = {
                name: max(cell_len(text) for text in [name, *cells.values()])
                for name, cells in (
                    ("Agent", agents),
                    ("Created", created),
                    ("Last Used", last_used),
                )
            }
            flexible = available - sum(fixed.values())
            if flexible >= FULL_TIME_WIDTH:
                break

        if (shortfall := MIN_FLEXIBLE_WIDTH * 2 - flexible) > 0:
            agent_width = max(MIN_AGENT_WIDTH, fixed["Agent"] - shortfall)
            agent_width = min(agent_width, fixed["Agent"])
            flexible += fixed["Agent"] - agent_width
            fixed["Agent"] = agent_width
            agents = {key: shorten(name, agent_width) for key, name in agents.items()}
        flexible = max(flexible, MIN_FLEXIBLE_WIDTH * 2)
        path_width = max(cell_len(row.path) for row in rows.values())
        path_width = max(MIN_FLEXIBLE_WIDTH, min(path_width, flexible // 2))
        title_width = flexible - path_width
        widths = {**fixed, "Session": title_width, "Path": path_width}
        for column in table.ordered_columns:
            column.width = widths[column.key.value or ""]

        for key, row in rows.items():
            cells = (
                agents[key],
                shorten(row.title, title_width),
                created[key],
                last_used[key],
                shorten_path(row.path, path_width),
            )
            for name, text in zip(COLUMNS, cells):
                # Text, because a string would be parsed as markup
                table.update_cell(key, name, Text(text), update_width=True)
        self._update_detail()

    def _update_detail(self) -> None:
        """Show the title and path of the highlighted session."""
        if self._highlighted is None:
            return
        row = self._rows[self._highlighted]
        # Text fills up to this many lines, plus one as words may not fill a line
        lines = 2 if self.size.height >= 24 else 1
        self.query_one("#session-detail").styles.height = (lines + 1) * 2
        for selector, text in (
            ("#session-title", row.title),
            ("#session-path", row.path),
        ):
            static = self.query_one(selector, widgets.Static)
            static.update(shorten_middle(text, max(2, static.size.width * lines)))

    async def dissmiss_with_session(self, row_key_value: str) -> Session | None:
        try:
            session_id = int(row_key_value)
        except ValueError:
            return
        db = DB()
        session = await db.session_get(session_id)
        self.dismiss(session)

    @on(widgets.Button.Pressed, "#resume")
    async def on_resume_button(self) -> None:
        table = self.session_table
        row_key, _ = table.coordinate_to_cell_key(table.cursor_coordinate)
        if row_key is None or row_key.value is None:
            return
        await self.dissmiss_with_session(row_key.value)

    @on(widgets.Button.Pressed, "#cancel")
    def on_cancel_button(self) -> None:
        self.dismiss()

    @on(widgets.DataTable.RowHighlighted)
    def on_data_table_row_highlighted(
        self, event: widgets.DataTable.RowHighlighted
    ) -> None:
        self.query_one("#resume").disabled = False
        if event.row_key is not None and event.row_key.value is not None:
            self._highlighted = event.row_key.value
            self._update_detail()

    @on(widgets.DataTable.RowSelected)
    async def on_data_table_row_selected(
        self, event: widgets.DataTable.RowSelected
    ) -> None:
        if event.row_key is None or event.row_key.value is None:
            return
        await self.dissmiss_with_session(event.row_key.value)


if __name__ == "__main__":
    from textual.app import App, ComposeResult

    class TApp(App):
        def on_mount(self):
            self.push_screen(SessionResumeModal())

    app = TApp()
    app.run()
