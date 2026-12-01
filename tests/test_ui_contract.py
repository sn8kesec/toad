"""Behavior that a visual change must not alter."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable

import pytest
from textual.color import Color
from textual.css.query import NoMatches
from textual.geometry import Region
from textual.widgets import Button, Checkbox, Footer, Input, Label, Select
from textual.widgets._key_panel import BindingsTable

from toad.acp import messages as acp_messages
from toad.agent_schema import Agent
from toad.agents import read_agents
from toad.app import ToadApp
from toad.screens.action_modal import ActionModal
from toad.screens.agent_modal import AgentModal
from toad.screens.command_edit_modal import CommandEditModal
from toad.screens.main import MainScreen
from toad.screens.permissions import PermissionsScreen
from toad.screens.session_resume_modal import SessionResumeModal
from toad.screens.sessions import SessionsScreen
from toad.screens.settings import SettingsScreen
from toad.screens.store import LauncherGridSelect, LauncherItem, StoreScreen
from toad.settings_schema import SCHEMA
from toad.ui_tokens import (
    CONTROL_CONTRAST,
    TEXT_CONTRAST,
    contrast_ratio,
    readable,
)
from toad.widgets.grid_select import GridSelect
from toad.widgets.question import Question
from toad.widgets.side_bar import SideBar
from toad.widgets.tool_call import ToolCall, ToolCallHeader

from ui_support import (
    CONTRACT_PATH,
    LAUNCHER_AGENTS,
    PERMISSION_DIFF,
    PERMISSION_OPTIONS,
    collect_contract,
    editable_settings,
    make_app,
    wait_for,
    wait_for_agents,
)

THEMES = next(
    field["choices"] for field in SCHEMA[0]["fields"] if field["key"] == "theme"
)
SIZES = [(140, 44), (100, 30), (80, 24)]
WIDE = SIZES[0]


def drive(
    app: ToadApp, steps: Callable[[Any], Awaitable[None]], size: tuple[int, int] = WIDE
) -> None:
    async def run() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            try:
                await steps(pilot)
            finally:
                # A pending question blinks the title, which can outlive the screens
                if (timer := app._terminal_title_flash_timer) is not None:
                    timer.stop()

    asyncio.run(run())


def screen_text(app: ToadApp) -> str:
    return "\n".join(
        "".join(segment.text for segment in strip)
        for strip in app.screen._compositor.render_strips()
    )


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "project"
    (path / "src").mkdir(parents=True)
    (path / "src" / "main.py").write_text("x = 1\n")
    return path


@pytest.fixture
def launched(monkeypatch) -> list[str]:
    """Agent identities the app was asked to launch."""
    identities: list[str] = []
    monkeypatch.setattr(
        ToadApp,
        "launch_agent",
        lambda self, identity, **kwargs: identities.append(identity),
    )
    return identities


# --- Recorded contract ------------------------------------------------------


def test_bindings_and_settings_match_recording():
    recorded = json.loads(CONTRACT_PATH.read_text("utf-8"))
    current = json.loads(json.dumps(collect_contract()))
    assert len(recorded["bindings"]) > 15
    assert current["bindings"] == recorded["bindings"]
    assert current["settings"] == recorded["settings"]


# --- Home -------------------------------------------------------------------


@pytest.mark.parametrize("index", range(len(LAUNCHER_AGENTS)))
def test_number_key_launches_agent_in_saved_order(project, launched, index):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press(str(index + 1))
        await wait_for(pilot, lambda: launched)
        assert launched == [LAUNCHER_AGENTS[index]]

    drive(make_app(project), steps)


def test_letter_key_launches_tenth_agent(project, launched):
    identities = sorted(asyncio.run(read_agents()))[:15]
    assert len(identities) >= 10

    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("a")
        await wait_for(pilot, lambda: launched)
        assert launched == [identities[9]]

    drive(make_app(project, launcher=identities), steps)


def test_unassigned_number_key_launches_nothing(project, launched):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("9")
        await pilot.pause(0.2)
        assert launched == []
        assert isinstance(pilot.app.screen, StoreScreen)

    drive(make_app(project), steps)


class MissingGrid(Exception):
    """A number key looked for a launcher grid that does not exist."""


@pytest.mark.xfail(
    strict=True, raises=MissingGrid, reason="An empty launcher has no grid to query"
)
def test_number_key_with_empty_launcher(project, launched):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        await wait_for(pilot, lambda: len(screen.query(GridSelect)) >= 2)
        await pilot.press("1")
        await pilot.pause(0.2)
        assert launched == []

    try:
        drive(make_app(project, launcher=[]), steps)
    except NoMatches as error:
        if "#launcher-grid-select" not in str(error):
            raise
        raise MissingGrid from error


class WrongAgent(Exception):
    """A number key launched another agent."""


@pytest.mark.xfail(
    strict=True, raises=WrongAgent, reason="A missing agent shifts index from label"
)
def test_number_key_after_missing_agent(project, launched):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("2")
        await wait_for(pilot, lambda: launched)
        if launched != ["openai.com"]:
            raise WrongAgent(launched)

    drive(make_app(project, launcher=["gone.example", "openai.com", "claude.com"]), steps)


def test_launcher_grid_holds_only_items_in_saved_order(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        grid = pilot.app.screen.query_one(LauncherGridSelect)
        assert all(isinstance(child, LauncherItem) for child in grid.children)
        assert [child.agent["identity"] for child in grid.children] == LAUNCHER_AGENTS

    drive(make_app(project), steps)


def test_every_agent_is_listed_on_home(project):
    async def steps(pilot) -> None:
        from toad.screens.store import AgentItem

        await wait_for_agents(pilot)
        listed = {item.agent["identity"] for item in pilot.app.screen.query(AgentItem)}
        expected = {
            identity
            for identity, agent in (await read_agents()).items()
            if agent["type"] in {"chat", "assistant", "coding"}
        }
        assert listed == expected

    drive(make_app(project), steps)


def test_space_launches_highlighted_and_enter_opens_details(project, launched):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("right", "space")
        await wait_for(pilot, lambda: launched)
        assert launched == [LAUNCHER_AGENTS[1]]
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, AgentModal))
        assert pilot.app.screen._agent["identity"] == LAUNCHER_AGENTS[1]
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, StoreScreen))

    drive(make_app(project), steps)


def test_space_in_details_launches(project, launched):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, AgentModal))
        await pilot.press("space")
        await wait_for(pilot, lambda: launched)
        assert launched == [LAUNCHER_AGENTS[0]]

    drive(make_app(project), steps)


def test_launcher_checkbox_round_trip(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, AgentModal))
        checkbox = pilot.app.screen.query_one("#launcher-checkbox", Checkbox)

        def saved() -> list[str]:
            return pilot.app.settings.get("launcher.agents", str).splitlines()

        assert checkbox.value
        checkbox.toggle()
        await pilot.pause()
        assert saved() == LAUNCHER_AGENTS[1:]
        checkbox.toggle()
        await pilot.pause()
        assert saved() == LAUNCHER_AGENTS

    drive(make_app(project), steps)


def test_launcher_arrow_keys(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        grid = pilot.app.screen.query_one(LauncherGridSelect)
        assert grid.has_focus and grid.highlighted == 0
        await pilot.press("right", "right")
        assert grid.highlighted == 2
        await pilot.press("left")
        assert grid.highlighted == 1
        await pilot.press("left", "left")
        assert grid.has_focus and grid.highlighted == 0
        for index in range(1, len(LAUNCHER_AGENTS)):
            await pilot.press("down")
            assert grid.has_focus and grid.highlighted == index
        await pilot.press("right")
        assert grid.has_focus and grid.highlighted == len(LAUNCHER_AGENTS) - 1
        await pilot.press("up")
        assert grid.highlighted == len(LAUNCHER_AGENTS) - 2

    drive(make_app(project), steps)


def test_arrow_keys_cross_sections(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        grids = list(screen.query(GridSelect))
        for grid, below in zip(grids, [*grids[1:], grids[0]]):
            assert screen.focused is grid and grid.highlighted == 0
            for _ in grid.children[1:]:
                await pilot.press("down")
            assert screen.focused is grid
            assert grid.highlighted == len(grid.children) - 1
            await pilot.press("down")
            assert screen.focused is below and below.highlighted == 0
        await pilot.press("up")
        assert screen.focused is grids[-1]
        assert grids[-1].highlighted == len(grids[-1].children) - 1
        await pilot.press("down")
        assert screen.focused is grids[0] and grids[0].highlighted == 0

    drive(make_app(project), steps)


def test_tab_order_on_home(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        grids = list(screen.query(GridSelect))
        assert [w for w in screen.focus_chain if isinstance(w, GridSelect)] == grids
        for grid in grids[1:]:
            await pilot.press("tab")
            assert screen.focused is grid and grid.highlighted == 0
            grid.highlight_last()
            assert grid.highlighted == len(grid.children) - 1
        await pilot.press("shift+tab")
        assert screen.focused is grids[-2]

    drive(make_app(project), steps)


def test_directory_edit(project):
    async def steps(pilot) -> None:
        from toad.widgets.directory_input import DirectoryInput

        await wait_for_agents(pilot)
        await pilot.press("ctrl+d")
        await pilot.pause()
        directory_input = pilot.app.screen.query_one(DirectoryInput)
        assert directory_input.has_focus
        assert directory_input.content_size.height == 1
        directory_input.value = str(project / "src")
        await pilot.press("enter")
        await pilot.pause()
        assert pilot.app.project_dir == (project / "src").resolve()

    drive(make_app(project), steps)


# --- Conversation and sidebar -------------------------------------------------


def test_sidebar_focus_and_dismiss(project):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        assert isinstance(screen, MainScreen)
        prompt = screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert screen.query_one(SideBar).has_focus_within
        await pilot.press("escape")
        await pilot.pause()
        assert prompt.has_focus_within

    drive(make_app(project, mode=None), steps)


def test_hidden_sidebar_opens_and_closes(project):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        side_bar = screen.query_one(SideBar)
        conversation = screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)
        await pilot.pause()
        assert side_bar.region.right <= 0
        assert conversation.region.width == pilot.app.size.width
        await pilot.press("ctrl+b")
        await wait_for(pilot, lambda: side_bar.region.x == 0)
        await pilot.press("escape")
        await wait_for(pilot, lambda: side_bar.region.right <= 0)
        assert conversation.prompt.has_focus_within

    drive(make_app(project, mode=None, ui={"column": False}, sidebar={"hide": True}), steps)


@pytest.mark.parametrize(
    "group, key, value, css_class",
    [
        ("ui", "compact-input", True, "-compact-input"),
        ("ui", "footer", False, "-hide-footer"),
        ("ui", "status-line", False, "-hide-status-line"),
        ("ui", "agent-title", False, "-hide-agent-title"),
        ("ui", "info-bar", False, "-hide-info-bar"),
        ("agent", "thoughts", False, "-hide-thoughts"),
        ("sidebar", "hide", True, "-hide-sidebar"),
    ],
)
def test_display_setting_toggles_class(project, group, key, value, css_class):
    async def steps(pilot) -> None:
        app = pilot.app
        assert not app.has_class(css_class)
        app.settings.set(f"{group}.{key}", value)
        await pilot.pause()
        assert app.has_class(css_class)
        hidden = {
            "-hide-footer": Footer,
            "-hide-status-line": "StatusLine",
            "-hide-agent-title": "AgentInfo",
            "-hide-info-bar": "#info-container",
        }.get(css_class)
        if hidden is not None:
            assert not app.screen.query(hidden).first().display

    drive(make_app(project, mode=None), steps)


def test_column_and_scrollbar_settings(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        app.settings.set("ui.column-width", 60)
        app.settings.set("ui.column", True)
        await pilot.pause()
        assert conversation.region.width <= 60
        app.settings.set("ui.scrollbar", "hidden")
        await pilot.pause()
        assert conversation.has_class("-scrollbar-hidden")
        app.settings.set("ui.sessions-bar", "never")
        await pilot.pause()
        assert not app.screen.query("SessionsTabs").first().display

    drive(make_app(project, mode=None), steps)


def test_session_switching(project):
    async def steps(pilot) -> None:
        app = pilot.app
        await app.new_session_screen(app.get_main_screen)
        await pilot.pause()
        assert app.current_mode == "session-2"
        app.screen.action_session_previous()
        await wait_for(pilot, lambda: app.current_mode == "session-1")
        app.screen.action_session_next()
        await wait_for(pilot, lambda: app.current_mode == "session-2")

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("sessions", [0, 1, 2])
def test_sessions_screen(project, sessions):
    async def steps(pilot) -> None:
        app = pilot.app
        for _ in range(sessions):
            await app.new_session_screen(app.get_main_screen)
        await pilot.pause()
        app.push_screen("sessions")
        await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
        await pilot.pause()
        assert len(app.screen.query("SessionSummary")) == sessions
        instructions = app.screen.query(".instructions").first()
        assert instructions.display is (sessions == 0)
        await pilot.press("escape")
        await wait_for(pilot, lambda: not isinstance(app.screen, SessionsScreen))

    drive(make_app(project), steps)


def test_agent_supplied_tool_title_is_literal(project):
    title = "[bold red]Read[/] [@click=app.quit]x[/]"

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await conversation.post(
            ToolCall(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "call-1",
                    "title": title,
                    "kind": "read",
                    "status": "failed",
                    "content": [],
                },
                id="call-1",
            )
        )
        await pilot.pause()
        header = pilot.app.screen.query_one(ToolCallHeader)
        content = header.visual
        assert title in content.plain
        # Failure is stated in words, not by color alone.
        assert "failed" in content.plain

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("opener, query", [("/", "SlashComplete"), ("@", "PathSearch")])
def test_prompt_search_shows_typed_text(project, opener, query):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        await wait_for(pilot, lambda: screen.conversation.prompt.has_focus_within)
        await pilot.press(opener)
        await wait_for(pilot, lambda: screen.query_one(f"{query} Input").has_focus)
        await pilot.press(*"zqj")
        await wait_for(pilot, lambda: "zqj" in screen_text(pilot.app))
        assert screen.query_one(f"{query} Input").content_size.height == 1

    drive(make_app(project, mode=None), steps)


def test_prompt_shows_typed_text_and_mode(project):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        prompt = screen.conversation.prompt
        container = prompt.query_one("#prompt-container")
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await pilot.press(*"zqj")
        await pilot.pause()
        assert "zqj" in screen_text(pilot.app)
        assert prompt.prompt_text_area.styles.border_top[0] == ""
        agent_border = container.styles.border_top[1]
        prompt.shell_mode = True
        await pilot.pause()
        # Shell mode must look different from agent mode
        assert container.styles.border_top[1] != agent_border

    drive(make_app(project, mode=None), steps)


# --- Permissions --------------------------------------------------------------

ANSWER_KEYS = [
    (["a"], "allow"),
    (["A"], "always"),
    (["r"], "reject"),
    (["R"], "never"),
    (["enter"], "allow"),
    (["down", "down", "enter"], "reject"),
    (["down", "down", "down", "down", "up", "enter"], "reject"),
]


def request(conversation, content: list[dict], kind: str) -> asyncio.Future:
    future = asyncio.get_running_loop().create_future()
    conversation.post_message(
        acp_messages.RequestPermission(
            options=[
                {"optionId": option.id, "name": option.text, "kind": option.kind}
                for option in PERMISSION_OPTIONS
            ],
            tool_call={
                "toolCallId": "call-1",
                "title": "Run [bold]tests[/]",
                "kind": kind,
                "content": content,
            },
            result_future=future,
        )
    )
    return future


def diff_content() -> list[dict]:
    path, _, old, new = PERMISSION_DIFF
    return [{"type": "diff", "path": path, "oldText": old, "newText": new}]


TEXT_CONTENT = [
    {"type": "content", "content": {"type": "text", "text": "rm -rf build"}}
]


@pytest.mark.parametrize("keys, expected", ANSWER_KEYS)
def test_diff_permission_answers(project, monkeypatch, keys, expected):
    delays: list[float] = []
    set_timer = PermissionsScreen.set_timer

    def record(self, delay, *args, **kwargs):
        delays.append(delay)
        return set_timer(self, delay, *args, **kwargs)

    monkeypatch.setattr(PermissionsScreen, "set_timer", record)

    async def steps(pilot) -> None:
        future = request(pilot.app.screen.conversation, diff_content(), "edit")
        await wait_for_diff(pilot)
        question = pilot.app.screen.question
        assert question.has_focus and question.selection == 0
        assert not future.done()
        await pilot.press(*keys)
        await wait_for(pilot, future.done)
        assert future.result().id == expected
        assert 0.4 in delays

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("keys, expected", ANSWER_KEYS)
def test_inline_permission_answers(project, keys, expected):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, TEXT_CONTENT, "execute")
        question = conversation.prompt.query_one(Question)
        await focus_request(pilot, question)
        assert question.selection == 0
        await pilot.press(*keys)
        await pilot.pause()
        assert future.done() and future.result().id == expected
        await wait_for(pilot, lambda: not question.display)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("content, kind", [(diff_content(), "edit"), (TEXT_CONTENT, "execute")])
def test_permission_click_highlights_without_submitting(project, content, kind):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, content, kind)
        if kind == "edit":
            await wait_for_diff(pilot)
        else:
            await wait_for(
                pilot, lambda: conversation.prompt.query_one(Question).display
            )
        question = pilot.app.screen.query(Question).last()
        await wait_for(pilot, lambda: len(question.query("Option")) == 4)
        await pilot.pause()
        await pilot.click(question.query("Option")[1])
        await pilot.pause(0.6)
        assert question.selection == 1
        assert not future.done()

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("size", SIZES)
def test_permission_options_are_reachable_and_ordered(project, size):
    async def steps(pilot) -> None:
        request(pilot.app.screen.conversation, diff_content(), "edit")
        await wait_for_diff(pilot)
        await pilot.pause(0.2)
        screen = pilot.app.screen
        options = list(screen.question.query("Option"))
        labels = [str(option.query_one("#label", Label).visual) for option in options]
        assert labels == [option.text for option in PERMISSION_OPTIONS]
        for option in options:
            assert screen.can_view_entire(option)
        assert screen.tool_container.region.width >= 20

    drive(make_app(project, mode=None), steps, size)


def test_dangerous_shell_command_is_highlighted(project):
    async def steps(pilot) -> None:
        text_area = pilot.app.screen.conversation.prompt.prompt_text_area
        safe = text_area.highlight_shell("ls")
        danger = text_area.highlight_shell("rm -rf /")

        def styles(content) -> set[str]:
            return {str(span.style) for span in content.spans}

        assert any("error" in style for style in styles(danger))
        assert not any("error" in style for style in styles(safe))

    drive(make_app(project, mode=None), steps)


async def focus_request(pilot, question) -> None:
    """Move to a request. It shows without the keyboard, and shift+tab moves to it."""
    await wait_for(pilot, lambda: question.display)
    await pilot.pause()
    assert not question.has_focus
    await pilot.press("shift+tab")
    await wait_for(pilot, lambda: question.has_focus)


async def wait_for_diff(pilot) -> None:
    """Open the permission screen, and wait for it to accept an answer.

    A request for changes shows without the keyboard, and shift+tab opens its screen.
    """
    prompt = pilot.app.screen.conversation.prompt
    await wait_for(
        pilot, lambda: prompt.request is not None and prompt.request.review is not None
    )
    await pilot.pause()
    assert not isinstance(pilot.app.screen, PermissionsScreen)
    assert prompt.prompt_text_area.has_focus
    await pilot.press("shift+tab")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, PermissionsScreen))
    await wait_for(pilot, lambda: pilot.app.screen.ready)
    await wait_for(pilot, lambda: pilot.app.screen.query("DiffView"))
    await wait_for(pilot, lambda: pilot.app.screen.navigator.option_count > 0)


async def open_install_prompt(pilot) -> tuple[AgentModal, str]:
    agent = (await read_agents())["claude.com"]
    command = agent["actions"]["*"]["install_acp"]["command"]
    modal = AgentModal(agent)
    pilot.app.push_screen(modal)
    await wait_for(pilot, lambda: pilot.app.screen is modal and modal.is_mounted)
    await pilot.pause()
    modal.action_select.value = "install_acp"
    await pilot.pause()
    modal.query_one("#run-action", Button).press()
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, CommandEditModal))
    await pilot.pause()
    return modal, command


def test_install_command_is_shown_and_cancel_runs_nothing(project, side_effects):
    async def steps(pilot) -> None:
        modal, command = await open_install_prompt(pilot)
        screen = pilot.app.screen
        assert screen.text_area.text == command
        assert screen.can_view_entire(screen.text_area)
        assert screen.focused.id == "ok"
        await pilot.press("escape")
        await wait_for(pilot, lambda: pilot.app.screen is modal)
        await pilot.pause(0.2)
        assert side_effects.executed == []

    drive(make_app(project), steps)


def test_install_runs_the_edited_command(project, side_effects):
    async def steps(pilot) -> None:
        await open_install_prompt(pilot)
        pilot.app.screen.text_area.text = "echo edited"
        assert side_effects.executed == []
        pilot.app.screen.query_one("#ok", Button).press()
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ActionModal))
        await wait_for(pilot, lambda: side_effects.executed)
        assert side_effects.executed == ["echo edited"]

    drive(make_app(project), steps)


@pytest.mark.parametrize("size", SIZES)
def test_diff_permission_shows_file_and_lines(project, size):
    async def steps(pilot) -> None:
        request(pilot.app.screen.conversation, diff_content(), "edit")
        await wait_for_diff(pilot)
        await pilot.pause(0.2)
        text = screen_text(pilot.app)
        for shown in ("src/upload.py", "send_once()", "send_again()"):
            assert shown in text

    drive(make_app(project, mode=None), steps, size)


@pytest.mark.parametrize("size", SIZES)
def test_inline_permission_shows_title_and_command(project, size):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        request(conversation, TEXT_CONTENT, "execute")
        question = conversation.prompt.query_one(Question)
        await focus_request(pilot, question)
        await pilot.pause(0.3)
        text = screen_text(pilot.app)
        for shown in ("Run [bold]tests[/]", "rm -rf build"):
            assert shown in text
        for option in PERMISSION_OPTIONS:
            assert option.text in text

    drive(make_app(project, mode=None), steps, size)


# --- Settings -----------------------------------------------------------------


def test_settings_search_and_names(project):
    expected = editable_settings()

    async def steps(pilot) -> None:
        app = pilot.app
        app.push_screen("settings")
        await wait_for(pilot, lambda: isinstance(app.screen, SettingsScreen))
        screen = app.screen

        def controls() -> set[str]:
            return {w.name for w in screen.query(".input") if w.name}

        await wait_for(pilot, lambda: controls() >= expected)
        assert controls() == expected
        assert screen.focused.id == "search"
        await pilot.press(*"theme")
        await pilot.pause()
        shown = [w.name for w in screen.query(".setting") if w.display]
        assert shown and all("theme" in name for name in shown)
        screen.query_one("#search", Input).value = ""
        await pilot.pause()
        assert all(w.display for w in screen.query(".setting"))

    drive(make_app(project), steps)


def test_settings_change_is_saved(project):
    async def steps(pilot) -> None:
        app = pilot.app
        app.action_settings()
        await wait_for(pilot, lambda: isinstance(app.screen, SettingsScreen))
        screen = app.screen
        await wait_for(
            pilot, lambda: any(s.name == "ui.theme" for s in screen.query(Select))
        )
        theme = next(s for s in screen.query(Select) if s.name == "ui.theme")
        theme.value = "nord"
        await pilot.pause()
        assert app.theme == "nord"
        await pilot.press("escape")
        await wait_for(pilot, lambda: not isinstance(app.screen, SettingsScreen))
        await wait_for(
            pilot,
            lambda: json.loads(app.settings_path.read_text())["ui"]["theme"] == "nord",
        )

    drive(make_app(project), steps)


# --- Colors ---------------------------------------------------------------------


@pytest.mark.parametrize("theme", THEMES)
def test_token_contrast(theme):
    app = ToadApp()
    app.theme = theme
    variables = app.get_css_variables()
    for surface in ("background", "ui-raised"):
        background = Color.parse(variables[surface])
        for token, minimum in (
            ("foreground", TEXT_CONTRAST),
            ("ui-muted", TEXT_CONTRAST),
            ("ui-focus", CONTROL_CONTRAST),
            ("ui-focus-alt", CONTROL_CONTRAST),
        ):
            ratio = contrast_ratio(Color.parse(variables[token]), background)
            assert ratio >= minimum, (token, surface, ratio)
    thumb = Color.parse(variables["scrollbar"])
    track = Color.parse(variables["scrollbar-background"])
    assert contrast_ratio(thumb, track) >= CONTROL_CONTRAST


@pytest.mark.parametrize("theme", ["ansi-dark", "ansi-light"])
def test_tokens_exist_on_ansi_themes(theme):
    app = ToadApp()
    app.theme = theme
    variables = app.get_css_variables()
    for token in (
        "ui-raised",
        "ui-line",
        "ui-muted",
        "ui-focus",
        "ui-focus-alt",
    ):
        assert variables[token]


def test_contrast_ratio():
    assert contrast_ratio(Color.parse("#000"), Color.parse("#fff")) == pytest.approx(21)
    assert contrast_ratio(Color.parse("#767676"), Color.parse("#fff")) == pytest.approx(
        4.54, abs=0.01
    )


def test_readable_continues_past_a_weak_color():
    background = Color.parse("#808080")
    weak = Color.parse("#8a8a8a")
    color = readable(weak, weak, (background,), TEXT_CONTRAST)
    assert contrast_ratio(color, background) >= TEXT_CONTRAST


# --- Help panel ---------------------------------------------------------------


async def help_text(pilot) -> str:
    await pilot.press("f1")
    await wait_for(pilot, lambda: pilot.app.screen.query(BindingsTable))
    await pilot.pause(0.2)
    table = pilot.app.screen.query_one(BindingsTable)
    region = Region(0, 0, table.size.width, table.virtual_size.height)
    return " ".join(strip.text for strip in table.render_lines(region))


def assert_listed(text: str, *descriptions: str) -> None:
    missing = [item for item in descriptions if item not in text]
    assert not missing, (missing, text)


def test_help_panel_lists_home_keys(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        assert_listed(
            await help_text(pilot),
            "Details",
            "Launch",
            "Quick launch",
            "Resume",
            "Directory",
            "Sessions",
            "Settings",
            "Help",
        )

    drive(make_app(project), steps)


def test_help_panel_lists_conversation_and_permission_keys(project):
    async def steps(pilot) -> None:
        assert_listed(
            await help_text(pilot), "Sidebar", "Sessions", "Settings", "Help", "Line"
        )
        await pilot.press("f1")
        request(pilot.app.screen.conversation, diff_content(), "edit")
        await wait_for_diff(pilot)
        assert_listed(
            await help_text(pilot),
            "Allow once",
            "Allow always",
            "Reject once",
            "Reject always",
            "Next",
            "Previous",
        )

    drive(make_app(project, mode=None), steps)


# --- Every screen, size, and theme ----------------------------------------------


@pytest.mark.parametrize("theme", [*THEMES, "ansi-dark", "ansi-light"])
def test_screens_mount(project, theme):
    async def steps(pilot) -> None:
        app = pilot.app
        app.theme = theme
        await wait_for_agents(pilot)
        agent: Agent = (await read_agents())["claude.com"]
        for screen in (
            lambda: AgentModal(agent),
            lambda: CommandEditModal("ls"),
            lambda: ActionModal("install", "example", "Install", "echo done"),
            SessionResumeModal,
            lambda: PermissionsScreen(PERMISSION_OPTIONS, [PERMISSION_DIFF]),
            lambda: "settings",
            lambda: "sessions",
        ):
            app.push_screen(screen())
            await pilot.pause()
            for size in SIZES:
                await pilot.resize_terminal(*size)
                await pilot.pause()
            app.pop_screen()
            await pilot.pause()
        await app.new_session_screen(app.get_main_screen)
        for size in SIZES:
            await pilot.resize_terminal(*size)
            await pilot.pause()
        assert isinstance(app.screen, MainScreen)

    drive(make_app(project), steps)


def test_screens_use_shared_control_styles():
    for screen in (
        MainScreen,
        StoreScreen,
        SettingsScreen,
        SessionsScreen,
        PermissionsScreen,
        AgentModal,
        SessionResumeModal,
        CommandEditModal,
        ActionModal,
    ):
        assert {"ToadScreen", "ToadModal"} & screen._css_type_names


@pytest.mark.parametrize("compact", [False, True])
def test_inline_approval_stands_out(project, compact):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        request(conversation, TEXT_CONTENT, "execute")
        question = conversation.prompt.query_one(Question)
        await wait_for(pilot, lambda: question.display)
        await pilot.pause()
        # A card of its own, marked as a request before and after it has the keyboard
        assert question.styles.border_top[0] == "round"
        assert "Approval request" in str(question.border_title)
        assert "tab" in str(question.border_subtitle)
        await focus_request(pilot, question)
        await pilot.pause()
        variables = pilot.app.get_css_variables()
        edge, color = question.styles.border_top
        assert edge == "round"
        assert color in {
            Color.parse(variables["ui-focus"]),
            Color.parse(variables["ui-focus-alt"]),
        }
        assert "esc" in str(question.border_subtitle)
        # Nothing about the request is dimmed while it waits
        for widget in (question, *question.query("#contents *"), *question.query("Option")):
            assert widget.opacity == 1
            assert "dim" not in str(widget.visual_style)

    drive(make_app(project, mode=None, ui={"compact-input": compact}), steps)


def test_option_picker_has_no_border(project):
    async def steps(pilot) -> None:
        from toad.widgets.option_picker import OptionPicker

        switcher = pilot.app.screen.query_one(OptionPicker)
        raised = Color.parse(pilot.app.get_css_variables()["ui-raised"])
        switcher.focus()
        await pilot.pause()
        assert switcher.styles.border_top[0] == ""
        assert switcher.styles.background == raised

    drive(make_app(project, mode=None), steps)
