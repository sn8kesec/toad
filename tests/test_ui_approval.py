"""What the user sees when an agent asks for approval."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import Button, TextArea

from toad.display_path import get_display_path, visible
from toad.screens.command_edit_modal import CommandEditModal
from toad.screens.permissions import PermissionsScreen

from test_ui_contract import (  # noqa: F401
    SIZES,
    TEXT_CONTENT,
    drive,
    project,
    request,
    screen_text,
    wait_for_diff,
)
from ui_support import PERMISSION_OPTIONS, make_app, wait_for


def diff(path: str) -> dict:
    return {"type": "diff", "path": path, "oldText": "old\n", "newText": "new\n"}


def labels(screen: PermissionsScreen) -> list[str]:
    return [str(option.prompt) for option in screen.navigator.options]


def ask_to_write(project, paths, check, size=SIZES[0]) -> None:
    async def steps(pilot) -> None:
        request(
            pilot.app.screen.conversation, [diff(str(path)) for path in paths], "edit"
        )
        await wait_for_diff(pilot)
        screen = pilot.app.screen
        await wait_for(pilot, lambda: screen.navigator.option_count == len(paths))
        await pilot.pause(0.2)
        await check(pilot, screen)

    drive(make_app(project, mode=None), steps, size)


# --- Paths ------------------------------------------------------------------------


def test_display_path(tmp_path):
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    for directory in (root / "src", outside):
        directory.mkdir(parents=True)
    (root / "link").symlink_to(outside)
    (root / "loop").symlink_to(root / "loop")
    (tmp_path / "alias").symlink_to(root)

    for path, expected in (
        ("src/a.py", "src/a.py"),
        (str(root / "src/a.py"), "src/a.py"),
        ("src/../b.py", "b.py"),
        ("new/file.py", "new/file.py"),
        (str(tmp_path / "alias/src/a.py"), "src/a.py"),
    ):
        assert get_display_path(path, root) == (expected, False)
    for path, expected in (
        ("../outside/a.py", outside / "a.py"),
        (str(root / "../outside/a.py"), outside / "a.py"),
        ("link/a.py", outside / "a.py"),
        ("/etc/hosts", Path("/etc/hosts").resolve()),
        (str(tmp_path / "project-2/a.py"), tmp_path / "project-2/a.py"),
    ):
        assert get_display_path(path, root) == (str(expected.resolve()), True)
    # A path that cannot be resolved is never shown as inside the project
    assert get_display_path("a\0b", root) == ("a\\x00b", True)
    assert get_display_path("a.py", tmp_path / "alias") == ("a.py", False)
    assert get_display_path("a/b.py", None) == ("a/b.py", False)


def test_visible_escapes_disguises():
    assert visible("a\x1b[2J\r\nb") == "a\\x1b[2J\\r\\nb"
    assert visible("gpj\u202e.exe") == "gpj\\u202e.exe"
    assert visible("a\u200bb\ufeff") == "a\\u200bb\\ufeff"
    assert visible("café/漢字 [b].py") == "café/漢字 [b].py"


def test_markup_in_filename_is_literal(project):
    name = "[bold red]a[/] [@click=app.quit]b[/].py"

    async def check(pilot, screen) -> None:
        assert labels(screen) == [name]
        assert not screen.navigator.options[0].prompt.spans

    ask_to_write(project, [name], check)


def test_control_characters_in_filename_are_visible(project):
    async def check(pilot, screen) -> None:
        assert labels(screen) == ["a\\x1b[2J\\u202eb.py"]
        text = screen_text(pilot.app)
        assert "\x1b" not in text and "\u202e" not in text

    ask_to_write(project, ["a\x1b[2J\u202eb.py"], check)


def test_files_with_one_name_look_different(project):
    async def check(pilot, screen) -> None:
        assert labels(screen) == ["a/config.py", "b/config.py"]
        text = screen_text(pilot.app)
        for path in ("a/config.py", "b/config.py"):
            assert text.count(path) == 2  # In the list and above the diff

    ask_to_write(project, ["a/config.py", project / "b" / "config.py"], check)


@pytest.mark.parametrize("size", SIZES)
def test_outside_path_is_marked(project, size):
    outside = (project.parent / "outside.py").resolve()

    async def check(pilot, screen) -> None:
        assert labels(screen) == [f"{outside}\noutside project"]
        assert "outside project" in screen_text(pilot.app)

    ask_to_write(project, ["../outside.py"], check, size)


@pytest.mark.parametrize("size", SIZES)
def test_long_path_leaves_room_for_diff_and_options(project, size):
    path = "/".join(f"directory{n:02}" for n in range(9)) + "/file.py"

    async def check(pilot, screen) -> None:
        assert screen.tool_container.region.width >= size[0] // 2
        for option in screen.question.query("Option"):
            assert screen.can_view_entire(option)
        navigator = screen.navigator
        shown = ""
        for y in range(navigator.max_scroll_y + 1):
            navigator.scroll_to(y=y, animate=False, immediate=True)
            await pilot.pause()
            region = navigator.content_region
            rows = screen_text(pilot.app).split("\n")[region.y : region.bottom]
            shown += "".join(row[region.x : region.right].strip() for row in rows)
        for part in path.split("/"):
            assert part in shown
        assert "new" in screen_text(pilot.app)

    ask_to_write(project, [path], check, size)


def test_selecting_a_file_shows_its_diff(project):
    paths = [f"file{n}.py" for n in range(12)]

    async def check(pilot, screen) -> None:
        for _ in range(12):
            if screen.navigator.highlighted == 11:
                break
            await pilot.press("j")
        assert screen.navigator.highlighted == 11
        await pilot.pause(0.5)
        assert screen_text(pilot.app).count("file11.py") == 2
        assert screen.question.has_focus

    ask_to_write(project, paths, check)


# --- Commands -----------------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
def test_install_command_and_buttons_are_visible(project, size):
    command = "curl -fsSL https://example.test/install.sh | bash"

    async def steps(pilot) -> None:
        pilot.app.push_screen(CommandEditModal(command))
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, CommandEditModal))
        await pilot.pause(0.2)
        screen = pilot.app.screen
        assert command in screen_text(pilot.app)
        for widget in (screen.query_one(TextArea), *screen.query(Button)):
            assert screen.region.contains_region(widget.region)
            assert widget.opacity == 1
        assert screen.focused.id == "ok"

    drive(make_app(project), steps, size)


@pytest.mark.parametrize("size", SIZES)
def test_inline_request_is_visible(project, size):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        request(conversation, TEXT_CONTENT, "execute")
        await wait_for(
            pilot, lambda: "rm -rf build" in screen_text(pilot.app)
        )
        text = screen_text(pilot.app)
        for option in PERMISSION_OPTIONS:
            assert option.text in text

    drive(make_app(project, mode=None), steps, size)
