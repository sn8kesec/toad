"""Settings, sessions, and resume screens."""

from __future__ import annotations

import json
from time import process_time

import pytest
from rich.cells import cell_len
from textual.widgets import Button, Checkbox, DataTable, Input, Static

from toad.db import DB
from toad.screens.session_resume_modal import (
    SessionResumeModal,
    shorten,
    shorten_path,
)
from toad.single_line import single_line
from toad.screens.sessions import SessionsScreen
from toad.screens.settings import SettingsScreen
from toad.widgets.session_summary import STATE_LABELS, SessionSummary

from test_ui_contract import SIZES, drive, project, screen_text  # noqa: F401
from ui_support import editable_settings, make_app, wait_for

LITERAL_TITLE = "[b]Fix[/] [@click=quit]x[/] [/z]"


# --- Settings -----------------------------------------------------------------


async def open_settings(pilot) -> SettingsScreen:
    pilot.app.action_settings()
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, SettingsScreen))
    screen = pilot.app.screen
    expected = editable_settings()
    await wait_for(
        pilot, lambda: {w.name for w in screen.query(".input") if w.name} == expected
    )
    await pilot.pause()
    return screen


@pytest.mark.parametrize("width, expected", [(140, 84), (100, 60), (99, 99), (80, 80)])
def test_settings_width(project, width, expected):
    async def steps(pilot) -> None:
        screen = await open_settings(pilot)
        assert screen.query_one("#contents").outer_size.width == expected

    drive(make_app(project), steps, (width, 30))


@pytest.mark.parametrize("size", SIZES)
def test_boolean_settings_are_one_row(project, size):
    async def steps(pilot) -> None:
        screen = await open_settings(pilot)
        checkboxes = list(screen.query(Checkbox))
        assert checkboxes
        for checkbox in checkboxes:
            title = checkbox.parent.query_one(".title", Static)
            assert title.region.y == checkbox.region.y
            assert title.region.x == checkbox.region.right
            assert title.region.right <= size[0]
            assert (checkbox.region.width, checkbox.region.height) == (3, 1)

    drive(make_app(project), steps, size)


def test_settings_groups_have_no_box(project):
    async def steps(pilot) -> None:
        screen = await open_settings(pilot)
        groups = list(screen.query(".setting-object"))
        assert groups
        for group in groups:
            assert group.styles.border_top[0] == ""
            assert len(group.query(".heading .title")) == 1

    drive(make_app(project), steps)


def test_focused_checkbox_is_highlighted_and_saved(project):
    async def steps(pilot) -> None:
        app = pilot.app
        screen = await open_settings(pilot)
        checkbox = next(
            c for c in screen.query(Checkbox) if c.name == "ui.compact-input"
        )
        before = checkbox.parent.styles.background
        checkbox.focus()
        await pilot.pause()
        assert checkbox.parent.styles.background != before
        assert "[ ] Compact text input?" in screen_text(app)
        await pilot.press("space")
        await pilot.pause()
        assert "[✓] Compact text input?" in screen_text(app)
        assert app.settings.get("ui.compact-input", bool) is True
        await pilot.click(checkbox)
        assert app.settings.get("ui.compact-input", bool) is False
        await pilot.press("enter", "escape")
        await wait_for(pilot, lambda: not isinstance(app.screen, SettingsScreen))
        await wait_for(
            pilot,
            lambda: json.loads(app.settings_path.read_text())["ui"].get(
                "compact-input"
            ),
        )

    drive(make_app(project), steps)


def test_search_hides_empty_groups(project):
    async def steps(pilot) -> None:
        screen = await open_settings(pilot)
        assert screen.focused is screen.search_input
        await pilot.press(*"compact")
        await pilot.pause()
        shown = [w.name for w in screen.query(".setting") if w.display]
        assert shown == ["user interface settings compact text input?"]
        assert [
            group.query_one(".heading .title", Static).content
            for group in screen.query(".setting-object")
            if group.display
        ] == ["User interface settings"]
        screen.query_one("#search", Input).value = ""
        await pilot.pause()
        assert all(w.display for w in screen.query(".setting-object"))

    drive(make_app(project), steps)


# --- Sessions -----------------------------------------------------------------


async def open_sessions(pilot, count: int) -> SessionsScreen:
    app = pilot.app
    for _ in range(count):
        await app.new_session_screen(app.get_main_screen)
    await pilot.pause()
    app.action_sessions()
    await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
    await pilot.pause(0.1)
    if app.session_tracker.session_count:
        await wait_for(
            pilot, lambda: app.screen.session_grid_select.highlighted is not None
        )
    return app.screen


@pytest.mark.parametrize("size", SIZES)
def test_no_sessions_names_keys(project, size):
    async def steps(pilot) -> None:
        await open_sessions(pilot, 0)
        text = screen_text(pilot.app)
        for key in ("space", "1-9 a-f", "ctrl+r", "esc"):
            assert key in text
        await pilot.press("down", "enter")
        assert isinstance(pilot.app.screen, SessionsScreen)
        await pilot.press("escape")
        await wait_for(
            pilot, lambda: not isinstance(pilot.app.screen, SessionsScreen)
        )

    drive(make_app(project), steps, size)


def test_enter_selects_one_session(project):
    """The keyboard works the first time the screen is opened."""

    async def steps(pilot) -> None:
        app = pilot.app
        screen = await open_sessions(pilot, 1)
        assert not screen.query_one(".instructions").display
        assert screen.focused is screen.session_grid_select
        await pilot.press("enter")
        await wait_for(pilot, lambda: not isinstance(app.screen, SessionsScreen))
        assert app.current_mode == "session-1"

    drive(make_app(project), steps)


@pytest.mark.parametrize("size", SIZES)
def test_session_rows_are_one_column(project, size):
    async def steps(pilot) -> None:
        app = pilot.app
        screen = await open_sessions(pilot, 3)
        rows = list(screen.query(SessionSummary))
        assert len({row.region.x for row in rows}) == 1
        # One line per session, or two on narrow screens
        assert {row.region.height for row in rows} == {1 if size[0] >= 100 else 2}
        grid = screen.session_grid_select
        assert grid.highlighted == 2
        await pilot.press("up", "up", "up")
        assert grid.highlighted == 0
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: app.current_mode == "session-2")

    drive(make_app(project), steps, size)


def test_only_one_session_is_current(project):
    async def steps(pilot) -> None:
        app = pilot.app
        for _ in range(3):
            await app.new_session_screen(app.get_main_screen)
        await app.switch_mode("session-1")
        screen = await open_sessions(pilot, 0)
        assert [s.id for s in screen.query(".-current")] == ["session-1"]
        assert screen_text(app).count("Current") == 1
        assert screen.session_grid_select.highlighted == 0

    drive(make_app(project), steps)


@pytest.mark.parametrize("size", SIZES)
def test_session_row_text_is_literal(project, size):
    async def steps(pilot) -> None:
        app = pilot.app
        screen = await open_sessions(pilot, 1)
        for state, (glyph, label) in STATE_LABELS.items():
            app.session_tracker.update_session(
                "session-1",
                title=LITERAL_TITLE,
                subtitle="[red]agent[/]",
                path="/[b]p[/]",
                state=state,
            )
            parts = (LITERAL_TITLE, "[red]agent[/]", "/[b]p[/]", label)
            await wait_for(
                pilot, lambda: all(part in screen_text(app) for part in parts)
            )
            text = screen_text(app)
            assert cell_len(glyph) == 1
            assert (glyph in text) == (state != "busy")
            assert "📁" not in text
        tooltip = screen.query_one("SessionSummary CondensedPath").tooltip
        assert str(tooltip) == "/[b]p[/]" and not isinstance(tooltip, str)

    drive(make_app(project), steps, size)


def test_closing_sessions_updates_rows(project):
    async def steps(pilot) -> None:
        app = pilot.app
        screen = await open_sessions(pilot, 2)
        app.session_tracker.close_session("session-1")
        await wait_for(pilot, lambda: len(screen.query(SessionSummary)) == 1)

    drive(make_app(project), steps)


# --- Resume -------------------------------------------------------------------

LONG_TITLE = "Add retry logic to the upload worker " * 5
LONG_PATH = "/home/user/" + "directory/" * 20 + "app"


@pytest.fixture
def resumed(monkeypatch) -> list:
    sessions: list = []
    original = SessionResumeModal.dismiss

    def dismiss(self, result=None):
        sessions.append(result)
        return original(self, result)

    monkeypatch.setattr(SessionResumeModal, "dismiss", dismiss)
    return sessions


async def open_resume(
    pilot, sessions: list[tuple[str, str]], agent: str = "Claude Code"
):
    """Open the dialog. Returns the expected row keys, most recent first."""
    db = DB()
    await db.create()
    ids = []
    for index, (title, path) in enumerate(sessions):
        pk = await db.session_new(
            title, agent, "claude.com", f"agent-{index}", meta={"cwd": path}
        )
        assert pk is not None
        ids.append(pk)
        async with db.open() as connection:
            await connection.execute(
                "UPDATE sessions SET created_at = ?, last_used = ? WHERE id = ?",
                ("2024-01-01T10:30:00", f"2024-02-{index + 1:02}T10:30:00", pk),
            )
            await connection.commit()
    modal = SessionResumeModal()
    pilot.app.push_screen(modal)
    await wait_for(pilot, lambda: pilot.app.screen is modal and modal.is_mounted)
    table = modal.session_table
    await wait_for(pilot, lambda: table.row_count == len(sessions))
    await pilot.pause(0.2)
    return modal, [str(pk) for pk in reversed(ids)]


def test_resume_table_fits_long_agent_name(project):
    async def steps(pilot) -> None:
        modal, _ = await open_resume(
            pilot, [(LONG_TITLE, LONG_PATH)], agent="An agent with a very long name"
        )
        table = modal.session_table
        assert table.virtual_size.width <= table.scrollable_content_region.width

    drive(make_app(project), steps, (80, 24))


@pytest.mark.parametrize("size", [*SIZES, (60, 20)])
def test_resume_table_fits(project, size):
    async def steps(pilot) -> None:
        modal, keys = await open_resume(
            pilot, [("Short", "/a"), (LONG_TITLE, LONG_PATH), ("漢字" * 40, "/漢字" * 40)]
        )
        table = modal.session_table
        assert [str(c.label) for c in table.ordered_columns] == [
            "Agent",
            "Session",
            "Created",
            "Last Used",
            "Path",
        ]
        assert [row.key.value for row in table.ordered_rows] == keys
        if size[0] >= 80:
            assert table.virtual_size.width <= table.scrollable_content_region.width
        for column in table.ordered_columns:
            for cell in table.get_column(column.key):
                assert cell_len(str(cell)) <= column.width
        row = [str(cell) for cell in table.get_row(keys[1])]
        assert row[1].endswith("…") and LONG_TITLE.startswith(row[1][:-1])
        assert row[4].startswith("…") and LONG_PATH.endswith(row[4][1:])
        for button in modal.query(Button):
            assert modal.region.contains_region(button.region)
        assert table.region.height >= 3

    drive(make_app(project), steps, size)


def test_resume_columns_follow_resize(project):
    async def steps(pilot) -> None:
        modal, keys = await open_resume(pilot, [(LONG_TITLE, LONG_PATH)] * 3)
        table = modal.session_table
        await pilot.press("down")
        await pilot.pause()

        def widths() -> dict:
            return {c.key.value: c.width for c in table.ordered_columns}

        wide = widths()
        for size, smaller in (((80, 24), True), ((140, 44), False)):
            await pilot.resize_terminal(*size)
            await pilot.pause(0.2)
            assert table.virtual_size.width <= table.scrollable_content_region.width
            assert (widths()["Session"] < wide["Session"]) is smaller
            assert table.cursor_row == 1
            assert [row.key.value for row in table.ordered_rows] == keys

    drive(make_app(project), steps)


def test_resume_text_is_literal(project):
    async def steps(pilot) -> None:
        modal, keys = await open_resume(
            pilot, [(f"{LITERAL_TITLE}\nsecond\x1b[31m line", "/[b]p[/]")]
        )
        cells = modal.session_table.get_row(keys[0])
        assert not any(isinstance(cell, str) for cell in cells)
        text = screen_text(pilot.app)
        assert text.count("/[b]p[/]") == 2
        assert f"{LITERAL_TITLE} second [31m line" in text
        assert "\x1b" not in text

    drive(make_app(project), steps)


@pytest.mark.parametrize("size", [(140, 44), (80, 24)])
@pytest.mark.parametrize("how", ["enter", "button", "double click"])
def test_shortened_sessions_resume_the_right_one(project, resumed, size, how):
    """Sessions that look the same in the table are still told apart."""

    async def steps(pilot) -> None:
        sessions = [(LONG_TITLE + str(n), f"/{n}{LONG_PATH}") for n in range(3)]
        modal, keys = await open_resume(pilot, sessions)
        table = modal.session_table
        assert len({str(table.get_row(key)[1]) for key in keys}) == 1
        if how == "double click":
            await pilot.click(table, offset=(3, 2))
            await pilot.pause()
            assert resumed == []
            await pilot.click(table, offset=(3, 2))
        else:
            await pilot.press("down")
            await pilot.pause()
            # All of the highlighted session can be read below the table
            detail = modal.query_one("#session-detail")
            shown = ""
            for y in range(detail.max_scroll_y + 1):
                detail.scroll_to(y=y, animate=False, immediate=True)
                await pilot.pause()
                shown += screen_text(pilot.app)
            for line in (LONG_TITLE + "1", f"/1{LONG_PATH}"):
                for part in line.replace("/", " ").split():
                    assert part in shown
            if how == "enter":
                await pilot.press("enter")
            else:
                await pilot.click("#resume")
        await wait_for(pilot, lambda: bool(resumed))
        assert str(resumed[0]["id"]) == keys[1]
        assert resumed[0]["title"] == LONG_TITLE + "1"

    drive(make_app(project), steps, size)


@pytest.mark.parametrize("how", ["escape", "cancel"])
def test_resume_cancel(project, resumed, how):
    async def steps(pilot) -> None:
        await open_resume(pilot, [("A", "/a")])
        if how == "escape":
            await pilot.press("escape")
        else:
            await pilot.click("#cancel")
        await wait_for(
            pilot, lambda: not isinstance(pilot.app.screen, SessionResumeModal)
        )
        assert resumed in ([], [None])

    drive(make_app(project), steps)


def test_resume_without_sessions(project):
    async def steps(pilot) -> None:
        modal, _ = await open_resume(pilot, [])
        assert modal.query_one("#resume", Button).disabled
        assert "Last Used" in screen_text(pilot.app)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()

    drive(make_app(project), steps)


def test_resume_ignores_bad_metadata(project):
    async def steps(pilot) -> None:
        db = DB()
        await db.create()
        for meta in ("[]", "{", "{}", '{"cwd": null}', '{"cwd": 3}'):
            pk = await db.session_new("T", "A", "a", "s")
            async with db.open() as connection:
                await connection.execute(
                    "UPDATE sessions SET meta_json = ? WHERE id = ?", (meta, pk)
                )
                await connection.commit()
        modal = SessionResumeModal()
        pilot.app.push_screen(modal)
        await wait_for(pilot, lambda: modal.is_mounted)
        await pilot.pause(0.2)
        table = modal.query_one(DataTable)
        assert sorted(str(cell) for cell in table.get_column("Path")) == [
            "",
            "",
            "",
            "",
            "3",
        ]

    drive(make_app(project), steps)


def test_shorten():
    assert shorten("abc", 3) == "abc"
    assert shorten("abcd", 3) == "ab…"
    assert shorten_path("/a/b/c", 4) == "…b/c"
    assert single_line("a\n\tb\x1bc  d") == "a b c  d"
    for width in range(1, 12):
        assert cell_len(shorten("漢字漢字漢字", width)) <= width
        assert cell_len(shorten_path("漢字漢字漢字", width)) <= width


@pytest.mark.parametrize(
    "friendly, compact",
    [
        ("just now", "just now"),
        ("1 minute ago", "1m ago"),
        ("59 minutes ago", "59m ago"),
        ("23 hours ago", "23h ago"),
        ("Sun Jan 28 10:30:00 2024", "2024-01-28"),
    ],
)
def test_compact_time(monkeypatch, friendly, compact):
    monkeypatch.setattr(
        SessionResumeModal, "friendly_time_ago", classmethod(lambda cls, _: friendly)
    )
    assert SessionResumeModal.compact_time_ago("2024-01-28T10:30:00") == compact


def test_shorten_path_keeps_graphemes_and_is_fast():
    family = "👨‍👩‍👧‍👦"
    assert shorten_path("abcdef", 0) == "…"
    assert shorten_path("e\u0301" * 5, 3) == "…e\u0301e\u0301"
    assert shorten_path(f"abc{family}", 3) == f"…{family}"
    assert shorten_path(f"abc{family}", 2) == "…"
    started = process_time()
    assert cell_len(shorten_path("漢" * 20_000, 40)) <= 40
    assert process_time() - started < 1


def test_resume_detail_shows_the_middle_of_long_text(project):
    """Sessions that differ only in the middle can be told apart."""

    async def steps(pilot) -> None:
        title = "start " * 90 + "TICKET-9 " + "end " * 60
        modal, _ = await open_resume(pilot, [(title, LONG_PATH)])
        detail = modal.query_one("#session-detail")
        assert detail.max_scroll_y > 0
        assert "TICKET-9" not in screen_text(pilot.app)
        # Tab reaches the text when it can be scrolled
        await pilot.press("tab")
        await wait_for(pilot, lambda: detail.has_focus)
        for _ in range(detail.max_scroll_y):
            await pilot.press("down")
            await pilot.pause(0.1)
            if "TICKET-9" in screen_text(pilot.app):
                break
        assert "TICKET-9" in screen_text(pilot.app)

    drive(make_app(project), steps, (80, 24))


def test_session_rows_have_no_control_characters(project):
    async def steps(pilot) -> None:
        app = pilot.app
        details = await app.new_session_screen(app.get_main_screen)
        app.session_tracker.update_session(
            details.mode_name,
            title="one\x1b[31m\ntwo",
            subtitle="sub\x1b]0;x\x07",
            path="/a\x1b[2Jb",
        )
        app.push_screen("sessions")
        await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
        await pilot.pause(0.2)
        text = screen_text(app)
        assert "\x1b" not in text and "\x07" not in text
        assert "two" in text
        tooltip = app.screen.query_one("SessionSummary CondensedPath").tooltip
        assert "\x1b" not in str(tooltip)

    drive(make_app(project), steps)


def test_clicking_a_boolean_title_toggles_it_once(project):
    async def steps(pilot) -> None:
        app = pilot.app
        app.push_screen("settings")
        await wait_for(pilot, lambda: isinstance(app.screen, SettingsScreen))
        screen = app.screen
        await wait_for(pilot, lambda: len(screen.query("BooleanRow")) > 3)
        await pilot.pause(0.3)
        row = screen.query("BooleanRow").first()
        row.scroll_visible(animate=False)
        await pilot.pause(0.2)
        checkbox = row.query_one(Checkbox)
        value = checkbox.value
        await pilot.click(row.query_one(".title"))
        await pilot.pause()
        assert checkbox.value is not value and checkbox.has_focus
        assert app.settings.get(checkbox.name, bool) is checkbox.value
        await pilot.click(checkbox)
        await pilot.pause()
        assert checkbox.value is value

    drive(make_app(project), steps)
