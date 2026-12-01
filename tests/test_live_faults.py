"""Faults found by running Toad by hand with live agents."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
from pathlib import Path

import pytest

from toad.acp import messages as acp_messages
from toad.shell import Shell
from toad.widgets.project_directory_tree import ProjectDirectoryTree

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import TEXT_CONTENT, diff_content, drive, request, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_prompt_keys import with_agent
from ui_support import make_app, wait_for

_REAL_CREATE_SUBPROCESS_SHELL = asyncio.create_subprocess_shell
_REAL_SHELL_START = Shell.start


# --- Approval card ----------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (80, 24)])
def test_edit_card_shows_the_file_and_the_draft(project, size):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        await pilot.press(*"mydraft")
        request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for(pilot, lambda: "src/upload.py" in screen_text(pilot.app))
        text = screen_text(pilot.app)
        assert "wishes to change 1 file" in text
        assert "shift+tab" in text
        assert "mydraft" in text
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
        # A directory that is gone is not inserted when it is selected
        (project / "later").mkdir()
        await tree.reload()
        await wait_for(pilot, lambda: "later" in str(tree.root.children[0].label))
        (project / "later").rmdir()
        tree.move_cursor(tree.root.children[0])
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert "later" not in prompt.text

    drive(make_app(project, mode=None), steps)


# --- Shell commands with no output ------------------------------------------------

SHELLS = [
    path for path in ("/bin/sh", "/bin/bash", "/bin/zsh") if Path(path).exists()
]
# Shells that edit the line themselves, which shows that they wait for one
LINE_EDITORS = [path for path in SHELLS if path != "/bin/sh"]


async def with_shell(pilot, project, command: str):
    """A conversation with a real shell."""
    conversation = pilot.app.screen.conversation
    shell = Shell(conversation, str(project), shell=command, start="PS1=")
    conversation._shell = shell
    _REAL_SHELL_START(shell)
    await shell.send("touch started", 80, 24)
    await wait_for(pilot, (project / "started").exists)
    return conversation, shell


async def close_shell(pilot, shell: Shell) -> None:
    if shell._process is not None and shell._process.returncode is None:
        # The shell hangs up its jobs
        os.kill(shell._process.pid, signal.SIGHUP)
        await pilot.pause(0.3)
        if shell._process.returncode is None:
            shell._process.kill()
    if shell._task is not None:
        await asyncio.wait({shell._task}, timeout=5)


async def wait_for_interruptible(
    pilot, shell: Shell, expected: bool, has_terminal: bool = False
) -> None:
    for _ in range(100):
        if await shell.is_interruptible(has_terminal) is expected:
            return
        await pilot.pause(0.1)
    raise AssertionError(f"interruptible is not {expected}")


# The setting may be more than the name of a shell, so `sh` is a parent of the shell
@pytest.mark.parametrize("command", [*SHELLS, *(f"{path}; true" for path in SHELLS)])
def test_command_in_the_foreground(project, monkeypatch, command):
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    async def steps(pilot) -> None:
        conversation, shell = await with_shell(pilot, project, command)
        try:
            await wait_for_interruptible(pilot, shell, False)
            # Twice, as the first may leave a terminal on display
            for _ in range(2):
                await shell.send("sleep 60", 80, 24)
                await pilot.pause(0.3)
                await wait_for_interruptible(pilot, shell, True)
                await pilot.press("ctrl+c")
                await wait_for_interruptible(pilot, shell, False)
            await shell.send("sleep 60 & echo $! > job.pid", 80, 24)
            await wait_for(pilot, lambda: (project / "job.pid").exists())
            await wait_for_interruptible(pilot, shell, False)
            os.kill(int((project / "job.pid").read_text()), signal.SIGKILL)
        finally:
            await close_shell(pilot, shell)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("command", LINE_EDITORS)
def test_the_terminal_of_a_command_that_was_interrupted(project, monkeypatch, command):
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    async def steps(pilot) -> None:
        conversation, shell = await with_shell(pilot, project, command)
        notices: list[str] = []
        pilot.app.notify = lambda message, **kwargs: notices.append(message)
        try:
            # One command of its own, and one with output
            running = project / "running"
            for text in ("while :; do :; done", "echo out; sleep 60"):
                await wait_for_interruptible(pilot, shell, False, has_terminal=True)
                running.unlink(missing_ok=True)
                await shell.send(f"touch running; {text}", 80, 24)
                await wait_for(pilot, running.exists)
                await pilot.pause(0.3)
                await wait_for_interruptible(pilot, shell, True, has_terminal=True)
                await shell.interrupt()
            await wait_for_interruptible(pilot, shell, False, has_terminal=True)
            # The command has stopped, so the key is for the app
            await pilot.press("ctrl+c")
            await wait_for(pilot, lambda: any("quit" in text for text in notices))
        finally:
            await close_shell(pilot, shell)

    drive(make_app(project, mode=None), steps)


class QuietShell:
    is_finished = False
    terminal = None

    def __init__(self, interruptible: bool) -> None:
        self.interruptible = interruptible
        self.interrupts = 0

    async def is_interruptible(self, has_terminal: bool) -> bool:
        return self.interruptible

    async def interrupt(self) -> None:
        self.interrupts += 1

    def update_size(self, width: int, height: int) -> None:
        pass


@pytest.mark.parametrize("interruptible", [True, False])
def test_ctrl_c_stops_a_command_before_the_turn(project, interruptible):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        conversation._shell = shell = QuietShell(interruptible)
        conversation.turn = "agent"
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: agent.cancels + shell.interrupts == 1)
        await pilot.pause(0.3)
        assert (shell.interrupts, agent.cancels) == (
            (1, 0) if interruptible else (0, 1)
        )

    drive(make_app(project, mode=None), steps)
