"""Reproductions of stability faults, each run in its own process.

    python stability_cases.py CASE DIRECTORY

Prints one line of JSON with the outcome:

- `ok`: Toad did the right thing
- `fault`: the case confirmed its fault (and that a second session still responds,
  if the fault is local to a session)
- `crash`: Toad exited with an error, with the name of the error
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shlex
import signal
import sys
from typing import Any, Awaitable, Callable, NoReturn

CASES: dict[str, Callable[[Harness], Awaitable[bool]]] = {}
"""Cases by name. A case returns `True` if Toad did the right thing."""

OPTIONS = [
    {"name": "Allow", "optionId": "allow", "kind": "allow_once"},
    {"name": "Reject", "optionId": "reject", "kind": "reject_once"},
]


def case(function):
    CASES[function.__name__] = function
    return function


def finish(outcome: str, detail: str = "") -> NoReturn:
    # Exit without cleaning up, which a hung app would not get through
    os.write(1, json.dumps({"outcome": outcome, "detail": detail}).encode() + b"\n")
    os._exit(0)


class Harness:
    """Runs a headless app in an isolated profile."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.project = directory / "project"
        self.project.mkdir(parents=True, exist_ok=True)
        self.app: Any = None
        self.pilot: Any = None

    @property
    def conversation(self):
        return self.app.screen.conversation

    def agent(self, *steps: dict) -> dict:
        """Agent data for a fake agent which runs steps for each prompt."""
        script = self.directory / "script.json"
        script.write_text(json.dumps({"prompt": steps}), "utf-8")
        agent = Path(__file__).with_name("fake_agent.py")
        command = shlex.join([sys.executable, str(agent), str(script)])
        return {
            "identity": "fake.test",
            "name": "Fake",
            "short_name": "fake",
            "run_command": {"*": command},
        }

    def start(self, agent: dict | None = None, mode: str | None = None):
        from toad import paths
        from toad.app import ToadApp

        settings = {
            "ui": {"theme": "tokyo-night"},
            "statistics": {"allow_collect": False},
            "notifications": {"system": "never"},
            "anon_id": "00000000-0000-0000-0000-000000000000",
        }
        (paths.get_config() / "toad.json").write_text(json.dumps(settings), "utf-8")
        self.app = ToadApp(agent, project_dir=str(self.project), mode=mode)
        return self.app.run_test(size=(120, 40))

    async def wait_for(
        self, condition: Callable[[], Any], timeout: float = 10
    ) -> bool:
        """Wait for a condition without the pilot, which waits on a hung app."""
        for _ in range(int(timeout / 0.05)):
            if condition():
                return True
            await asyncio.sleep(0.05)
        return bool(condition())

    async def prompt(self, text: str = "go") -> None:
        """Submit a prompt to the agent, and wait for the turn to start."""
        from toad import messages

        conversation = self.conversation
        assert await self.wait_for(lambda: conversation.agent_ready), "agent not ready"
        conversation.post_message(messages.UserInputSubmitted(text, shell=False))
        assert await self.wait_for(lambda: conversation.turn is not None), "no turn"

    async def second_session_responds(self) -> bool:
        from toad.screens.main import MainScreen

        await self.app.new_session_screen(lambda: MainScreen(self.project))
        responded = asyncio.Event()
        self.conversation.call_later(responded.set)
        return await self.wait_for(responded.is_set)

    def request_permission(self, *, diff: bool = False, options=OPTIONS):
        """Ask for permission, and get the future for the answer."""
        from toad.acp import messages

        content = (
            {"type": "diff", "path": "a.py", "oldText": "a", "newText": "b"}
            if diff
            else {"type": "content", "content": {"type": "text", "text": "run ls"}}
        )
        future = asyncio.get_running_loop().create_future()
        tool_call = {"toolCallId": "call", "title": "Run", "content": [content]}
        self.conversation.post_message(
            messages.RequestPermission(options, tool_call, future)
        )
        return future

    def post_tool_call(self, tool_id: str, *, update: bool = False, **tool_call) -> str:
        """Post a tool call, and get the id of its widget."""
        from toad.acp import messages

        tool_call = {
            "sessionUpdate": "tool_call",
            "toolCallId": tool_id,
            "title": tool_id,
            **tool_call,
        }
        message = (
            messages.ToolCallUpdate(tool_call, {})
            if update
            else messages.ToolCall(tool_call)
        )
        self.conversation.post_message(message)
        return message.tool_id

    async def fill(self, lines: int) -> None:
        """Post a block with a number of lines."""
        from toad.widgets.note import Note

        await self.conversation.post(Note("x\n" * lines))
        await self.pilot.pause(0.4)

    def find(self, widget_id: str):
        return self.conversation.contents.query_one_optional(f"#{widget_id}")


def in_shell_session(function):
    """Run a case in a session with no agent."""

    async def run(harness: Harness) -> bool:
        async with harness.start() as pilot:
            harness.pilot = pilot
            await pilot.pause(0.5)
            result = await function(harness)
            await pilot.pause(0.5)
            return result

    run.__name__ = function.__name__
    return case(run)


# Crashes


@in_shell_session
async def unhandled_error(harness: Harness) -> bool:
    """Not a fault, but a check of the crash report."""
    harness.app.call_later(lambda: 1 // 0)
    return True


@in_shell_session
async def agent_fail_markup(harness: Harness) -> bool:
    from toad.agent import AgentFail

    harness.conversation.post_message(AgentFail("failed", details="Error [/foo]"))
    return True


@in_shell_session
async def rename_markup(harness: Harness) -> bool:
    from toad.agent import AgentBase

    class Agent(AgentBase):
        async def set_session_name(self, name: str) -> None:
            pass

        async def stop(self) -> None:
            pass

        def get_info(self):
            from textual.content import Content

            return Content("agent")

    Agent.__abstractmethods__ = frozenset()
    harness.conversation.agent = Agent(harness.project)
    await harness.conversation.slash_command("/toad:rename [/x]")
    return True


@in_shell_session
async def late_session_update(harness: Harness) -> bool:
    from toad import messages

    harness.app.session_tracker.close_session(harness.app.screen.id)
    harness.conversation.post_message(messages.SessionUpdate(state="idle"))
    return True


@in_shell_session
async def permission_dropped(harness: Harness) -> bool:
    future = harness.request_permission(diff=True)
    await harness.pilot.pause(1)
    future.cancel()
    await harness.pilot.press("a")
    await harness.pilot.pause(1)
    return True


@in_shell_session
async def unlisted_mode(harness: Harness) -> bool:
    from toad.acp import messages

    harness.conversation.post_message(messages.SetModes("gone", {}))
    return True


@in_shell_session
async def command_without_description(harness: Harness) -> bool:
    from toad.acp import messages

    harness.conversation.post_message(
        messages.AvailableCommandsUpdate([{"name": "x"}])
    )
    return True


@in_shell_session
async def tab_open_quote(harness: Harness) -> bool:
    prompt = harness.conversation.prompt
    prompt.shell_mode = True
    prompt.text = "echo 'a"
    prompt.focus()
    await harness.pilot.press("tab")
    return True


@in_shell_session
async def no_options(harness: Harness) -> bool:
    harness.request_permission(options=[])
    await harness.pilot.pause(1)
    await harness.pilot.press("enter")
    return True


@in_shell_session
async def damaged_history(harness: Harness) -> bool:
    path = harness.conversation.prompt_history.path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"input": "a"}\nbroken\n', "utf-8")
    await harness.pilot.press("up")
    return True


# Turns that never end


async def _check_turn_ends(harness: Harness, *steps: dict) -> bool:
    """Check that a turn ends, or that only its own session is stuck."""
    async with harness.start(harness.agent(*steps)):
        await harness.prompt()
        conversation = harness.conversation
        if await harness.wait_for(lambda: conversation.turn == "client", timeout=6):
            return True
        assert await harness.second_session_responds(), "other sessions are stuck"
        finish("fault", "the turn did not end")


@case
async def agent_exit(harness: Harness) -> bool:
    return await _check_turn_ends(harness, {"exit": 0})


@case
async def long_line(harness: Harness) -> bool:
    return await _check_turn_ends(
        harness, {"fill": 11_000_000}, {"response": {"stopReason": "end_turn"}}
    )


@case
async def duplicate_response(harness: Harness) -> bool:
    response = {"response": {"stopReason": "end_turn"}}
    agent = harness.agent(response, response, {"sleep": 0.5}, {"text": "later"})
    async with harness.start(agent):
        await harness.prompt()
        conversation = harness.conversation

        def has_later() -> bool:
            from toad.widgets.agent_response import AgentResponse

            return any(
                "later" in response.source
                for response in conversation.query(AgentResponse)
            )

        if await harness.wait_for(has_later, timeout=6):
            return True
        assert conversation.agent._agent_task.done(), "the reader is still running"
        assert await harness.second_session_responds(), "other sessions are stuck"
        finish("fault", "output after the response was lost")


@in_shell_session
async def double_enter(harness: Harness) -> bool:
    futures = [harness.request_permission() for _ in range(3)]
    await harness.pilot.pause(1)
    await harness.pilot.press("enter", "enter")
    await harness.pilot.pause(1)
    for _ in range(4):
        await harness.pilot.press("enter")
        await harness.pilot.pause(0.6)
    answered = [future.done() for future in futures]
    assert answered[0], "the first request was not answered"
    if all(answered):
        return True
    assert await harness.second_session_responds(), "other sessions are stuck"
    finish("fault", f"answered {answered}")


@case
async def shell_start(harness: Harness) -> bool:
    from toad import messages

    async with harness.start():
        conversation = harness.conversation
        conversation._shell = None
        conversation.working_directory = str(harness.directory / "gone")
        conversation.post_message(messages.UserInputSubmitted("ls", shell=True))
        await asyncio.sleep(2)
        responded = asyncio.Event()
        conversation.call_later(responded.set)
        if await harness.wait_for(responded.is_set, timeout=5):
            return True
        finish("fault", "the conversation is stuck")


@case
async def agent_orphan(harness: Harness) -> bool:
    agent = harness.agent()
    pid_path = harness.directory / "pid"
    command = agent["run_command"]["*"]
    agent["run_command"]["*"] = (
        f"sleep 60 & echo $! > {shlex.quote(str(pid_path))}; {command}"
    )
    async with harness.start(agent):
        conversation = harness.conversation
        assert await harness.wait_for(lambda: conversation.agent_ready)
        pid = int(pid_path.read_text())
        await conversation.agent.stop()

        def stopped() -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False

        if await harness.wait_for(stopped, timeout=6):
            return True
        os.kill(pid, signal.SIGKILL)
        finish("fault", "a process outlived its agent")


# Approvals


@in_shell_session
async def typing_answers_permission(harness: Harness) -> bool:
    conversation = harness.conversation
    conversation.prompt.focus()
    await harness.pilot.press("h", "e", "l")
    future = harness.request_permission()
    await harness.pilot.pause(0.5)
    await harness.pilot.press("a")
    await harness.pilot.pause(0.6)
    if future.done():
        finish("fault", f"typing answered {future.result().kind}")
    assert conversation.prompt.text == "hela", "the draft changed"
    return True


# Scrolling


@in_shell_session
async def follow_after_cursor(harness: Harness) -> bool:
    window = harness.conversation.window
    await harness.fill(100)
    assert window.scroll_y == window.max_scroll_y, "not at the end to begin with"
    await harness.pilot.press("alt+up")
    await harness.pilot.pause(0.5)
    await harness.pilot.press("alt+down")
    await harness.pilot.pause(1)
    await harness.fill(60)
    await harness.pilot.pause(1)
    if window.scroll_y == window.max_scroll_y:
        return True
    finish("fault", f"at {window.scroll_y} of {window.max_scroll_y}")


@in_shell_session
async def prune_moves_reader(harness: Harness) -> bool:
    window = harness.conversation.window
    for _ in range(6):
        await harness.fill(380)
    window.scroll_to(y=window.max_scroll_y - 600, animate=False)
    await harness.pilot.pause(0.5)
    assert window.scroll_y < window.max_scroll_y, "did not scroll up"
    for _ in range(3):
        await harness.fill(380)
    if window.scroll_y < window.max_scroll_y:
        return True
    finish("fault", "moved to the end")


TEXT_CONTENT = {"type": "content", "content": {"type": "text", "text": "a\nb"}}


@in_shell_session
async def update_collapses_tool(harness: Harness) -> bool:
    widget_id = harness.post_tool_call(
        "tool", status="in_progress", content=[TEXT_CONTENT]
    )
    await harness.pilot.pause(0.5)
    tool_call = harness.find(widget_id)
    tool_call.expanded = True
    await harness.pilot.pause(0.3)
    harness.post_tool_call(
        "tool", update=True, status="completed", content=[TEXT_CONTENT]
    )
    await harness.pilot.pause(0.7)
    if tool_call.expanded:
        return True
    finish("fault", "an update collapsed the tool call")


@in_shell_session
async def prune_running_tool(harness: Harness) -> bool:
    widget_id = harness.post_tool_call("tool", status="in_progress")
    await harness.pilot.pause(0.5)
    for _ in range(3):
        await harness.fill(1500)
    if harness.find(widget_id) is not None:
        return True
    harness.post_tool_call("tool", update=True, status="completed")
    await harness.pilot.pause(1)
    assert harness.find(widget_id) is not None, "the update was dropped"
    finish("fault", "a running tool call was removed, and came back at the end")


# Wasted work


@in_shell_session
async def hidden_diff(harness: Harness) -> bool:
    from textual_diff_view import DiffView

    diff = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "b\n"}
    widget_id = harness.post_tool_call("tool", status="completed", content=[diff])
    await harness.pilot.pause(1)
    tool_call = harness.find(widget_id)
    assert not tool_call.expanded, "expanded by default"
    if not tool_call.query(DiffView):
        return True
    finish("fault", "a diff was built while collapsed")


@case
async def scan_at_launch(harness: Harness) -> bool:
    from toad import directory

    scanned: list[Path] = []
    scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await scan(root, **kwargs)

    directory.scan = record_scan
    async with harness.start():
        await asyncio.sleep(3)
        if not scanned:
            return True
        finish("fault", "scanned the project with no path search open")


@case
async def scan_ignores_cancel(harness: Harness) -> bool:
    import threading

    from toad import directory

    release = threading.Event()
    for name in "ab":
        (harness.project / name).mkdir()
    scan_directory = directory.ScanJob._scan_directory

    def slow_scan(self, root, path_filter=None):
        release.wait(20)
        return scan_directory(self, root, path_filter)

    directory.ScanJob._scan_directory = slow_scan
    task = asyncio.create_task(directory.scan(harness.project))
    await asyncio.sleep(0.5)
    task.cancel()
    done, _ = await asyncio.wait([task], timeout=3)
    release.set()
    if done and task.cancelled():
        return True
    finish("fault", "the scan went on after it was cancelled")


def stub_side_effects(name: str) -> None:
    """Disable side effects on the desktop and network, and processes the case does not need."""
    from toad.app import ToadApp
    from toad.directory_watcher import DirectoryWatcher
    from toad.shell import Shell

    class Captured:
        async def wait(self) -> None:
            pass

    for method in ("run_version_check", "set_process_title", "system_notify"):
        setattr(ToadApp, method, lambda *args, **kwargs: None)
    setattr(ToadApp, "copy_to_clipboard", lambda *args, **kwargs: None)
    setattr(ToadApp, "capture_event", lambda *args, **kwargs: Captured())
    setattr(DirectoryWatcher, "start", lambda self: None)
    if name != "shell_start":
        setattr(Shell, "start", lambda self: self._ready_event.set())


def main() -> None:
    name, directory = sys.argv[1], Path(sys.argv[2])
    for kind in ("CONFIG", "DATA", "STATE", "CACHE"):
        os.environ[f"XDG_{kind}_HOME"] = str(directory / kind.lower())
    stub_side_effects(name)
    try:
        passed = asyncio.run(CASES[name](Harness(directory)))
    except AssertionError as error:
        finish("invalid", str(error))
    except BaseException as error:
        # Workers wrap the original error
        finish("crash", type(getattr(error, "error", error)).__name__)
    finish("ok" if passed else "invalid")


if __name__ == "__main__":
    main()
