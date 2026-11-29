"""Layout of Home and the agent details, and the fractal."""

from __future__ import annotations

import asyncio

import pytest
from textual.command import CommandPalette
from textual.geometry import Region
from textual.widgets import Button, Checkbox, Digits, Footer, Select
from textual.widgets._footer import FooterKey
from textual.widgets._key_panel import BindingsTable

from toad.agents import read_agents
from toad.screens.agent_modal import AgentModal, _get_description
from toad.screens.fractal_modal import FractalModal
from toad.screens.permissions import PermissionsScreen
from toad.screens.store import (
    AgentItem,
    DirectoryDisplay,
    LauncherItem,
    StoreScreen,
)
from toad.widgets.condensed_path import CondensedPath
from toad.widgets.directory_input import DirectoryInput
from toad.widgets.grid_select import GridSelect
from toad.widgets.mandelbrot import Mandelbrot

from test_ui_contract import SIZES, drive, project, screen_text  # noqa: F401
from ui_support import (
    LAUNCHER_AGENTS,
    PERMISSION_DIFF,
    PERMISSION_OPTIONS,
    make_app,
    wait_for,
    wait_for_agents,
)

LINKS = {
    "https://github.com/batrachianai/toad",
    "https://github.com/batrachianai/toad/discussions",
    "https://github.com/sponsors/willmcgugan",
}


def in_view(screen, widget) -> bool:
    return widget.region.height > 0 and screen.can_view_entire(widget)


# --- Layout -------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
def test_launcher_fits_without_scrolling(project, size):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        assert screen.container.scroll_y == 0
        items = list(screen.query(LauncherItem))
        assert [item.agent["identity"] for item in items] == LAUNCHER_AGENTS
        rows = 2 if size[0] < 100 else 1
        text = screen_text(pilot.app)
        for item in items:
            assert item.region.height == rows
            assert in_view(screen, item)
            for label in ("#digit", "#name", "#author", "#description"):
                assert in_view(screen, item.query_one(label)), label
            assert item.agent["name"] in text
        for item in screen.query(AgentItem):
            assert item.region.height == rows
        assert not screen.query(Digits)
        assert not screen.query(Mandelbrot)

    drive(make_app(project), steps, size)


def test_rows_change_height_on_resize(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        item = pilot.app.screen.query(LauncherItem).first()
        for width, rows in ((100, 1), (99, 2), (100, 1)):
            await pilot.resize_terminal(width, 30)
            await wait_for(pilot, lambda: item.region.height == rows)

    drive(make_app(project), steps)


@pytest.mark.parametrize("size", SIZES)
def test_header_is_one_row_with_version_and_directory(project, size):
    import toad

    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        row = screen_text(pilot.app).splitlines()[0]
        assert "Toad" in row and f"v{toad.get_version()}" in row
        assert row.rstrip().endswith("/")
        assert pilot.app.screen.query_one("#header").region.height == 2
        assert pilot.app.screen.query_one(CondensedPath).region.width > 10

    drive(make_app(project), steps, size)


def test_click_edits_directory_and_escape_dismisses(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        display = pilot.app.screen.query_one(DirectoryDisplay)
        path = display.query_one(CondensedPath)
        await pilot.click(path, offset=(path.size.width - 3, 0))
        await pilot.pause()
        directory_input = display.query_one(DirectoryInput)
        assert directory_input.has_focus and directory_input.region.height == 1
        assert directory_input.region.width > 60
        await pilot.press("escape")
        await pilot.pause()
        assert not display.edit and path.region.height == 1

    drive(make_app(project), steps)


def test_sections_are_plain_and_outside_grids(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        headings = list(screen.query(".heading"))
        assert [str(heading.render()) for heading in headings] == [
            "Your agents",
            "Recommended",
            "Chat and assistants",
            "Coding agents",
        ]
        for heading in headings:
            assert not heading.visual.spans
            assert not any(isinstance(node, GridSelect) for node in heading.ancestors)

    drive(make_app(project), steps)


@pytest.mark.parametrize("launcher", [[], ["gone.example"]])
def test_home_mounts_without_launcher_items(project, launcher):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        await wait_for(pilot, lambda: len(screen.query(AgentItem)) > 5)
        assert not screen.query(LauncherItem)
        assert len(screen.query(".agents-picker")) == 3
        assert len(screen.query(".no-agents")) == 1
        assert "Your agents" not in screen_text(pilot.app)
        # An empty launcher must not trap the arrow keys
        pickers = list(screen.query(".agents-picker"))
        for _ in range(3):
            if pickers[0].has_focus:
                break
            await pilot.press("down")
            await pilot.pause()
        assert pickers[0].has_focus

    drive(make_app(project, launcher=launcher), steps)


@pytest.mark.parametrize("size", SIZES)
def test_last_agent_scrolls_to_credits_and_links_open(project, size, side_effects):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        await pilot.press("up")
        await pilot.pause()
        credits = screen.query_one("#credits")
        await wait_for(pilot, lambda: in_view(screen, credits))
        assert in_view(screen, screen.query(AgentItem).last())
        text = screen_text(pilot.app)
        assert "Edinburgh, Scotland" in text
        for row, line in enumerate(text.splitlines()):
            for label in ("Repository", "Discussions", "@willmcgugan"):
                if label in line:
                    await pilot.click(offset=(line.index(label) + 1, row))
                    await pilot.pause()
        assert set(side_effects.opened) == LINKS

    drive(make_app(project), steps, size)


def test_sponsor_row_opens_link_not_details(project, side_effects):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        grid = screen.query("#sponsored-agents GridSelect").first(GridSelect)
        assert [type(child) is AgentItem for child in grid.children][-1] is False
        for key in ("enter", "space"):
            grid.focus()
            grid.highlight_last()
            await pilot.press(key)
            await pilot.pause(0.1)
            assert isinstance(pilot.app.screen, StoreScreen)
        assert side_effects.opened == ["https://github.com/sponsors/willmcgugan"] * 2

    drive(make_app(project), steps)


def test_names_are_literal():
    """Catalogue names are shown as written."""
    agents = asyncio.run(read_agents())
    agent = {**agents["claude.com"], "name": "[red]x[/red]", "author_name": "[b]y"}
    for item in (AgentItem(agent), LauncherItem("1", agent)):
        labels = {label.id: label for label in item.compose()}
        assert labels["name"].visual.plain == "[red]x[/red]"
        assert labels["author"].visual.plain == "[b]y"


# --- Keys ---------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
def test_highlight_is_always_visible(project, size):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        for key in ["down"] * 32 + ["up"] * 32 + ["tab"] * 4 + ["shift+tab"] * 4:
            await pilot.press(key)
            grid = screen.focused
            assert isinstance(grid, GridSelect)
            item = grid.children[grid.highlighted]
            await wait_for(pilot, lambda: in_view(screen, item), timeout=2)

    drive(make_app(project), steps, size)


def test_click_highlights_without_moving_then_opens(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        screen = pilot.app.screen
        # The list is longer than the screen and only its start is in view
        screen.container.scroll_to(y=14, animate=False)
        await pilot.pause()
        grid = screen.query(GridSelect).last()
        item = [item for item in grid.children if in_view(screen, item)][-2]
        region = item.region
        await pilot.click(item)
        await pilot.pause()
        assert grid.has_focus and grid.children[grid.highlighted] is item
        assert item.region == region
        await pilot.click(item)
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, AgentModal))
        assert pilot.app.screen._agent["identity"] == item.agent["identity"]

    drive(make_app(project), steps, (80, 24))


@pytest.mark.parametrize("size", SIZES)
def test_footer_fits(project, size):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        footer = pilot.app.screen.query_one(Footer)
        await wait_for(pilot, lambda: footer.query(FooterKey))
        await pilot.pause(0.2)
        keys = list(footer.query(FooterKey))
        shown = {key.description for key in keys}
        assert {"Details", "Launch", "Resume", "Directory", "Help"} <= shown
        assert ({"Sessions", "Settings"} <= shown) is (size[0] >= 100)
        palette = footer.query_one(".-command-palette").region
        for key in keys:
            if not key.has_class("-command-palette"):
                assert key.region.right <= palette.x, key.description

    drive(make_app(project), steps, size)


def test_hidden_footer_keys_are_in_help_panel(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.press("f1")
        await wait_for(pilot, lambda: pilot.app.screen.query(BindingsTable))
        await pilot.pause(0.2)
        table = pilot.app.screen.query_one(BindingsTable)
        region = Region(0, 0, table.size.width, table.virtual_size.height)
        text = " ".join(strip.text for strip in table.render_lines(region))
        for description in (
            "Cursor Up",
            "Focus Next",
            "Quick launch",
            "Sessions",
            "Settings",
        ):
            assert all(word in text for word in description.split()), description

    drive(make_app(project), steps, (80, 24))


def test_multiple_columns_remain_the_default(project):
    async def steps(pilot) -> None:
        from textual.widgets import Static

        grid = GridSelect()
        await pilot.app.screen.mount(grid)
        await grid.mount_all(Static(str(index)) for index in range(6))
        await pilot.pause()
        width, _ = grid.grid_size
        assert width > 1
        grid.focus()
        await pilot.pause()
        await pilot.press("down")
        assert grid.highlighted == width

    drive(make_app(project), steps)


# --- Agent details ------------------------------------------------------------


@pytest.mark.parametrize("installed", [True, False])
@pytest.mark.parametrize("size", SIZES)
def test_agent_details_fit(project, size, installed, monkeypatch):
    from toad.screens import agent_modal

    monkeypatch.setattr(agent_modal, "_is_acp_installed", lambda agent: installed)

    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        agent = (await read_agents())["openai.com"]
        screen = AgentModal(agent)
        await pilot.app.push_screen(screen)
        await pilot.pause(0.6)
        select = screen.query_one("#action-select", Select)
        assert select.has_focus
        for widget in (
            screen.query_one("#launcher-checkbox", Checkbox),
            select,
            screen.query_one("#run-action", Button),
            screen.query_one("#description-container"),
            *screen.query("#acp-warning"),
        ):
            assert in_view(screen, widget), widget
        assert len(screen.query("#acp-warning")) == (not installed)
        assert screen.max_scroll_y == 0

    drive(make_app(project), steps, size)


def test_details_show_the_full_description():
    for agent in asyncio.run(read_agents()).values():
        text = _get_description(agent)
        plain = " ".join(text.split())
        assert agent["description"].split()[0] in plain
        if "[" not in agent["description"]:
            description = " ".join(agent["description"].split()).rstrip(".")
            assert plain.count(description) >= 1
        assert agent["help"].strip().splitlines()[0] in text


# --- Fractal --------------------------------------------------------------------


async def open_fractal(pilot) -> Mandelbrot:
    await pilot.press("ctrl+p")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, CommandPalette))
    await pilot.press(*"fractal")
    await pilot.pause(0.5)
    await pilot.press("enter")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, FractalModal))
    await pilot.pause()
    return pilot.app.screen.query_one(Mandelbrot)


@pytest.mark.parametrize("size", SIZES)
def test_fractal_opens_from_palette_and_zooms(project, size):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        mandelbrot = await open_fractal(pilot)
        screen = pilot.app.screen
        assert in_view(screen, mandelbrot) and in_view(screen, screen.query_one("#help"))
        before = mandelbrot.set_region
        await pilot.mouse_down(mandelbrot, offset=(10, 5))
        await wait_for(pilot, lambda: mandelbrot.set_region != before)
        assert mandelbrot.set_region.x_max - mandelbrot.set_region.x_min < 3
        await pilot.mouse_up(mandelbrot, offset=(10, 5))
        await pilot.pause()
        assert pilot.app.mouse_captured is None
        stopped = mandelbrot.set_region
        await pilot.pause(0.2)
        assert mandelbrot.set_region == stopped
        await pilot.mouse_down(mandelbrot, offset=(10, 5), control=True)
        await wait_for(pilot, lambda: mandelbrot.set_region != stopped)
        assert mandelbrot.zoom_scale < 1
        await pilot.mouse_up(mandelbrot, offset=(10, 5), control=True)
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, StoreScreen))

    drive(make_app(project), steps, size)


def test_closing_fractal_while_zooming_stops_it(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        mandelbrot = await open_fractal(pilot)
        await pilot.mouse_down(mandelbrot, offset=(10, 5))
        await pilot.pause(0.1)
        assert pilot.app.mouse_captured is mandelbrot
        timer = mandelbrot.zoom_timer
        stops = []
        stop = timer.stop
        timer.stop = lambda: (stops.append(True), stop())
        await pilot.press("escape")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, StoreScreen))
        await wait_for(pilot, lambda: not mandelbrot.is_attached)
        await pilot.pause(0.1)
        assert pilot.app.mouse_captured is None
        assert stops

    drive(make_app(project), steps)


def test_removing_fractal_releases_mouse(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        mandelbrot = await open_fractal(pilot)
        await pilot.mouse_down(mandelbrot, offset=(10, 5))
        await pilot.pause(0.1)
        # Unlike closing the screen, this does not release the mouse by itself
        await mandelbrot.remove()
        assert pilot.app.mouse_captured is None
        await pilot.press("escape")

    drive(make_app(project), steps)


def test_fractal_is_not_offered_on_approval_screens(project):
    async def steps(pilot) -> None:
        app = pilot.app

        def offered(screen) -> bool:
            return "Fractal" in {
                command.title for command in app.get_system_commands(screen)
            }

        await wait_for_agents(pilot)
        assert offered(app.screen)
        await app.push_screen(PermissionsScreen(PERMISSION_OPTIONS, [PERMISSION_DIFF]))
        assert not offered(app.screen)
        app.pop_screen()
        await app.push_screen(FractalModal())
        assert not offered(app.screen)

    drive(make_app(project), steps)


def test_fractal_help_fits_a_short_terminal(project):
    async def steps(pilot) -> None:
        await wait_for_agents(pilot)
        await pilot.app.push_screen(FractalModal())
        await pilot.pause()
        text = screen_text(pilot.app)
        assert "ctrl+click to zoom out" in text
        assert "esc Close" in text
        await pilot.press("escape")
        await wait_for(pilot, lambda: not isinstance(pilot.app.screen, FractalModal))

    drive(make_app(project), steps, (80, 18))


def test_fractal_is_offered_on_home_only(project):
    async def steps(pilot) -> None:
        app = pilot.app

        def offered() -> bool:
            return "Fractal" in {c.title for c in app.get_system_commands(app.screen)}

        assert offered()
        await app.new_session_screen(app.get_main_screen)
        await pilot.pause()
        assert not offered()

    drive(make_app(project), steps)
