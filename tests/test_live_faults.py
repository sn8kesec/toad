"""Faults found by running Toad by hand with live agents."""

from __future__ import annotations

import asyncio
import shutil

import pytest

from toad.acp import messages as acp_messages
from toad.shell import Shell
from toad.widgets.project_directory_tree import ProjectDirectoryTree
from toad.widgets.question import Question

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import TEXT_CONTENT, diff_content, drive, request, screen_text
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for

_REAL_CREATE_SUBPROCESS_SHELL = asyncio.create_subprocess_shell
_REAL_SHELL_START = Shell.start


# --- Approval card ----------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (80, 24)])
def test_edit_card_shows_the_file_and_the_draft(project, size):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        question = conversation.prompt.query_one(Question)
        request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for(pilot, lambda: "src/upload.py" in screen_text(pilot.app))
        text = screen_text(pilot.app)
        assert "wishes to change 1 file" in text
        assert "shift+tab" in text
        assert question.region.height <= 7
        prompt = conversation.prompt.prompt_text_area
        assert pilot.app.screen.region.contains_region(prompt.region)
        conversation.prompt.cancel_requests()
        # The same card shows the options of the next request
        request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: "Always reject" in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps, size)


# --- Tool results -----------------------------------------------------------------


@pytest.mark.parametrize("raw", [{"a": 1}, "text", ["a"], 1, None])
def test_tool_output_may_be_any_json(tmp_path, raw):
    async def run() -> list:
        target = Target()
        posted: list = []
        target.post_message = lambda message: posted.append(message) or True
        agent = make_agent(tmp_path, target)
        call = {"toolCallId": "call", "title": "Run"}
        for update in (
            {"sessionUpdate": "tool_call", "rawInput": raw, "status": "pending"},
            {
                "sessionUpdate": "tool_call_update",
                "status": "completed",
                "rawOutput": raw,
            },
        ):
            response = await agent.server.call(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": "s", "update": {**call, **update}},
                }
            )
            assert response is None
        return posted

    posted = asyncio.run(run())
    assert isinstance(posted[0], acp_messages.ToolCall)
    assert posted[1].tool_call["status"] == "completed"


# --- A project that goes away -----------------------------------------------------


def test_a_removed_project_types_nothing(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        tree = pilot.app.screen.query_one(ProjectDirectoryTree)
        await wait_for(pilot, lambda: bool(tree.root.children))
        source = next(node for node in tree.root.children if "src" in str(node.label))
        source.expand()
        await wait_for(pilot, lambda: bool(source.children))
        # A directory in the project, then the project
        shutil.move(project / "src", project.parent / "src")
        await tree.reload()
        await pilot.pause(0.3)
        assert prompt.text == ""
        shutil.move(project, project.parent / "away")
        for _ in range(2):
            await tree.reload()
            await pilot.pause(0.3)
        assert prompt.text == ""
        # The tree fills again when the project is back, and a file can be inserted
        shutil.move(project.parent / "away", project)
        (project / "back.py").write_text("")
        await tree.reload()
        await wait_for(pilot, lambda: bool(tree.root.children))
        tree.focus()
        await wait_for(pilot, lambda: tree.has_focus)
        tree.move_cursor(tree.root.children[0])
        await pilot.press("enter")
        await wait_for(pilot, lambda: "back.py" in prompt.text)

    drive(make_app(project, mode=None), steps)


# --- Shell commands with no output ------------------------------------------------


def test_foreground_command_of_a_real_shell(project, monkeypatch):
    """A background job is not a command that Ctrl+C would stop."""
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        shell = Shell(conversation, str(project), shell="/bin/sh", start="PS1=")
        conversation._shell = shell
        _REAL_SHELL_START(shell)
        await shell.wait_for_ready()
        assert not shell.is_command_running
        await asyncio.sleep(0.5)
        try:
            await shell.send("sleep 30", 80, 24)
            await wait_for(pilot, lambda: shell.is_command_running)
            assert conversation._terminal is None
            await pilot.press("ctrl+c")
            await wait_for(pilot, lambda: not shell.is_command_running)
            await shell.send("sleep 30 &", 80, 24)
            await asyncio.sleep(0.5)
            assert not shell.is_command_running
            await shell.send("kill $!", 80, 24)
            await asyncio.sleep(0.3)
        finally:
            if shell._process is not None and shell._process.returncode is None:
                shell._process.kill()

    drive(make_app(project, mode=None), steps)


class QuietShell:
    is_finished = False
    terminal = None

    def __init__(self, running: bool) -> None:
        self.is_command_running = running
        self.interrupts = 0

    async def interrupt(self) -> None:
        self.interrupts += 1

    def update_size(self, width: int, height: int) -> None:
        pass


@pytest.mark.parametrize("running", [True, False])
def test_ctrl_c_stops_a_command_that_printed_nothing(project, running):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        conversation._shell = shell = QuietShell(running)
        notices: list[str] = []
        app.notify = lambda message, **kwargs: notices.append(message)
        await pilot.press("ctrl+c")
        await pilot.pause(0.3)
        assert shell.interrupts == int(running)
        assert any("quit" in notice for notice in notices) is not running

    drive(make_app(project, mode=None), steps)
