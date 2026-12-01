"""Faults found by running Toad by hand with live agents."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shlex
import shutil
import signal
import sys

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
        request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for(pilot, lambda: "src/upload.py" in screen_text(pilot.app))
        text = screen_text(pilot.app)
        assert "wishes to change 1 file" in text
        assert "shift+tab" in text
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


async def ignores_interrupt(pilot, shell: Shell, directory: Path) -> None:
    """A command that goes on after an interrupt gets the next one too."""
    script = directory / "ignore.py"
    script.write_text(
        "import signal, sys, time\n"
        "count = 0\n"
        "def handle(*_):\n"
        "    global count\n"
        "    count += 1\n"
        "    open(f'count-{count}', 'w').close()\n"
        "    if count == 3: sys.exit()\n"
        "signal.signal(signal.SIGINT, handle)\n"
        "open('count-0', 'w').close()\n"
        "while True: time.sleep(0.1)\n"
    )
    for count in range(4):
        (directory / f"count-{count}").unlink(missing_ok=True)
    await shell.send(f"{shlex.quote(sys.executable)} ignore.py", 80, 24)
    for count in range(4):
        await wait_for(pilot, (directory / f"count-{count}").exists)
        if count < 3:
            assert shell.is_command_running
            await pilot.press("ctrl+c")
    await wait_for(pilot, lambda: not shell.is_command_running)


@pytest.mark.parametrize("start", ["PS1=", "sleep 1; PS1="])
def test_command_of_a_real_shell(project, monkeypatch, start):
    """Ctrl+C is for a command while it runs in the foreground, and not after."""
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        shell = Shell(conversation, str(project), shell="/bin/sh", start=start)
        conversation._shell = shell
        _REAL_SHELL_START(shell)
        assert not shell.is_command_running
        notices: list[str] = []
        pilot.app.notify = lambda message, **kwargs: notices.append(message)
        try:
            # The first command, which is sent before the shell has started
            await ignores_interrupt(pilot, shell, project)
            assert notices == []
            await shell.send("cat > input.txt", 80, 24)
            await pilot.pause(0.5)
            await shell.send_input("typed")
            await shell.write("\x04")
            await wait_for(pilot, lambda: not shell.is_command_running)
            assert (project / "input.txt").read_text() == "typed\n"
            # A command is followed when it waits for another
            await shell.send("sleep 0.5", 80, 24)
            await shell.send("sleep 1", 80, 24)
            await wait_for(pilot, lambda: shell._reported_count == shell._sent_count - 1)
            assert shell.is_command_running
            await wait_for(pilot, lambda: not shell.is_command_running)
            # A directory whose name has meaning to printf
            odd = project / "100%s\\c"
            odd.mkdir()
            await shell.send(f"cd {shlex.quote(str(odd))}", 80, 24)
            await wait_for(pilot, lambda: not shell.is_command_running)
            await wait_for(
                pilot, lambda: conversation.working_directory == str(odd.resolve())
            )
            await shell.send("cd ..", 80, 24)
            await wait_for(pilot, lambda: not shell.is_command_running)
            # An external command, one that the shell itself runs, and one with output
            for command in ("sleep 30", "read answer", "echo out; sleep 30"):
                await shell.send(command, 80, 24)
                await pilot.pause(0.5)
                assert shell.is_command_running
                await pilot.press("ctrl+c")
                await wait_for(pilot, lambda: not shell.is_command_running)
                await pilot.pause(0.3)
                assert notices == []
                # The command has stopped, so the key is for the app
                await pilot.press("ctrl+c")
                await wait_for(pilot, lambda: any("quit" in text for text in notices))
                notices.clear()
                # The next one must not quit
                pilot.app.last_ctrl_c_time = -60.0
            await ignores_interrupt(pilot, shell, project)
            assert notices == []
            # The key was typed in the terminal
            await shell.send("sleep 30", 80, 24)
            await pilot.pause(0.5)
            await shell.write("\x03")
            await wait_for(pilot, lambda: not shell.is_command_running)
            await shell.send("sleep 30 & echo $! > job.pid", 80, 24)
            await wait_for(pilot, (project / "job.pid").exists)
            await wait_for(pilot, lambda: not shell.is_command_running)
            pid = int((project / "job.pid").read_text())
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        finally:
            if shell._process is not None and shell._process.returncode is None:
                # The shell hangs up its jobs
                os.kill(shell._process.pid, signal.SIGHUP)
                await pilot.pause(0.3)
                if shell._process.returncode is None:
                    shell._process.kill()
            if shell._task is not None:
                await asyncio.wait({shell._task}, timeout=5)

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


def test_ctrl_c_stops_the_turn_when_no_command_runs(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        conversation._shell = shell = QuietShell(False)
        conversation.turn = "agent"
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: agent.cancels == 1)
        await pilot.pause(0.3)
        assert (agent.cancels, shell.interrupts) == (1, 0)

    drive(make_app(project, mode=None), steps)


def test_reports_may_be_split(project):
    shell = Shell(Target(), str(project))
    shell._sent_count = 2
    report = "\x1b]2025;/a;1\x1b\\\x1b]2025;/b;2\x1b\\"
    for character in report[:-12]:
        shell._read_reports(character)
    assert shell._reported_count == 1 and shell.is_command_running
    for character in report[-12:]:
        shell._read_reports(character)
    assert not shell.is_command_running
    shell._sent_count = 4
    shell._read_reports("out\x1b[0m" + report.replace(";1\x1b", ";3\x1b").replace(";2\x1b", ";4\x1b"))
    assert not shell.is_command_running


def test_a_shell_that_reports_nothing_is_used(project, monkeypatch):
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr("toad.shell.STARTUP_TIMEOUT_SECONDS", 0.3)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        shell = Shell(conversation, str(project), shell="sleep 30")
        _REAL_SHELL_START(shell)
        try:
            await asyncio.wait_for(shell.wait_for_ready(), 5)
        finally:
            assert shell._task is not None
            shell._task.cancel()
            await asyncio.wait({shell._task}, timeout=5)

    drive(make_app(project, mode=None), steps)
