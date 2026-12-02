"""Faults found by running Toad by hand with live agents."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
from contextlib import suppress
from pathlib import Path

import pytest

from toad.acp import messages as acp_messages
from toad.shell import Shell
from toad.widgets.conversation import Conversation
from toad.widgets.project_directory_tree import ProjectDirectoryTree

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import TEXT_CONTENT, diff_content, drive, request, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_prompt_keys import with_agent
from ui_support import make_app, wait_for

# Before the fixture for all tests replaces them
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


@pytest.mark.parametrize(
    "command, expected",
    [
        ("zsh", "exec zsh"),
        (" /bin/bash --norc -i ", "exec /bin/bash --norc -i"),
        ("~/.local/bin/fish", "exec ~/.local/bin/fish"),
        ("exec zsh -l", "exec zsh -l"),
        ("$SHELL", None),
        ("command zsh", None),
        ("nix-shell", None),
        ("sudo -u x zsh", None),
        (". ./zsh", None),
        ("FOO=1 zsh", None),
        ("zsh; true", None),
        ("sleep 1 & zsh", None),
        ("'/a b/zsh'", None),
    ],
)
def test_command_that_starts_the_shell(project, monkeypatch, command, expected):
    started: list[str] = []

    async def create(command: str, **kwargs):
        started.append(command)
        raise OSError("not started")

    monkeypatch.setattr(asyncio, "create_subprocess_shell", create)

    class Target:
        def notify(self, *args, **kwargs) -> None:
            pass

        def post_message(self, message) -> None:
            pass

    shell = Shell(Target(), str(project), shell=command)
    asyncio.run(shell.run())
    assert started == [expected or command]
    assert shell._has_shell_pid is (expected is not None)


@pytest.mark.parametrize("command", [*SHELLS, "exec /bin/sh", "/bin/sh; true"])
def test_command_in_the_foreground(project, monkeypatch, command):
    is_plain = ";" not in command
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    # No startup files of the developer
    monkeypatch.setenv("HOME", str(project))
    monkeypatch.setenv("ZDOTDIR", str(project))
    # Or zsh asks a new user
    (project / ".zshrc").touch()
    # As when nothing was printed; a prompt or an echo may be
    monkeypatch.setattr(Conversation, "_terminal", None)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        shell = Shell(conversation, str(project), shell=command, start="PS1=")
        conversation._shell = shell
        _REAL_SHELL_START(shell)
        interrupted = project / "interrupted"

        async def run(text: str, file: str) -> None:
            await shell.send(text, 80, 24)
            await wait_for(pilot, lambda: (project / file).exists())

        try:
            await shell.wait_for_ready()
            assert not shell.is_foreground_busy
            await run("touch started", "started")
            await wait_for(pilot, lambda: not shell.is_foreground_busy)
            await run(
                "sh -c 'trap \"touch interrupted; exit\" INT; touch running; "
                "while :; do sleep 0.1; done'",
                "running",
            )
            if not is_plain:
                # Not the process of the shell, so the key is for others
                await pilot.pause(0.3)
                assert not shell.is_foreground_busy
                return
            await wait_for(pilot, lambda: shell.is_foreground_busy)
            await conversation.action_interrupt()
            await wait_for(pilot, interrupted.exists)
            await wait_for(pilot, lambda: not shell.is_foreground_busy)
            # A job in the background is not a command to interrupt
            await run("sleep 60 & echo $! > job.pid", "job.pid")
            await wait_for(pilot, lambda: not shell.is_foreground_busy)
            await pilot.pause(0.3)
            assert not shell.is_foreground_busy
        finally:
            with suppress(OSError, ValueError):
                os.kill(int((project / "job.pid").read_text()), signal.SIGKILL)
            if shell.master is not None:
                # The commands, and then the shells
                with suppress(OSError):
                    os.killpg(os.tcgetpgrp(shell.master), signal.SIGKILL)
            if shell._process is not None and shell._process.returncode is None:
                with suppress(ProcessLookupError):
                    os.kill(shell._process.pid, signal.SIGHUP)
                await pilot.pause(0.3)
                if shell._process.returncode is None:
                    shell._process.kill()
            if shell._task is not None:
                await asyncio.wait({shell._task}, timeout=5)
        assert not shell.is_foreground_busy

    drive(make_app(project, mode=None), steps)


class QuietShell:
    is_finished = False
    terminal = None

    def __init__(self, busy: bool) -> None:
        self.is_foreground_busy = busy
        self.interrupts = 0

    async def interrupt(self) -> None:
        self.interrupts += 1

    def update_size(self, width: int, height: int) -> None:
        pass


@pytest.mark.parametrize("busy", [True, False])
def test_ctrl_c_stops_a_command_before_the_turn(project, busy):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        conversation._shell = shell = QuietShell(busy)
        conversation.turn = "agent"
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: agent.cancels + shell.interrupts == 1)
        await pilot.pause(0.3)
        assert (shell.interrupts, agent.cancels) == ((1, 0) if busy else (0, 1))

    drive(make_app(project, mode=None), steps)
