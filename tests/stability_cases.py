"""Reproductions of stability faults, each run in its own process.

    python stability_cases.py CASE DIRECTORY

Prints one line of JSON with the outcome:

- `ok`: Toad did the right thing
- `fault`: the case confirmed its fault (and that a second session still responds,
  if the fault is local to a session)
- `crash`: Toad exited with an error, with the name of the error, and the functions in
  Toad that it passed through
- `invalid`: the case did not get as far as its fault
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import shlex
import sys
import traceback
from typing import Any, Awaitable, Callable, NoReturn

import psutil

CASES: dict[str, Callable[[Harness], Awaitable[bool]]] = {}
"""Cases by name. A case returns `True` if Toad did the right thing."""

OPTIONS = [
    {"name": "Allow", "optionId": "allow", "kind": "allow_once"},
    {"name": "Reject", "optionId": "reject", "kind": "reject_once"},
]


def case(function):
    CASES[function.__name__] = function
    return function


def finish(outcome: str, detail: str = "", functions: tuple[str, ...] = ()) -> NoReturn:
    result = {"outcome": outcome, "detail": detail, "functions": functions}
    os.write(1, json.dumps(result).encode() + b"\n")
    # Exit without closing the app, which a hung app would not get through
    for process in psutil.Process().children(recursive=True):
        with suppress(psutil.Error):
            process.kill()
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

    def has_note() -> bool:
        from toad.widgets.note import Note

        return any(
            "Error [/foo]" in str(note.render())
            for note in harness.conversation.query(Note)
        )

    assert await harness.wait_for(has_note, timeout=3), "no note"
    return True


@in_shell_session
async def rename_markup(harness: Harness) -> bool:
    from toad.agent import AgentBase

    class Agent(AgentBase):
        async def set_session_name(self, name: str) -> bool:
            return True

        async def stop(self) -> None:
            pass

        def get_info(self):
            from textual.content import Content

            return Content("agent")

    Agent.__abstractmethods__ = frozenset()
    harness.conversation.agent = Agent(harness.project)
    await harness.conversation.slash_command("/toad:rename [/x]")
    from toad.widgets.flash import Flash

    flash = harness.conversation.query_one(Flash)
    assert "[/x]" in str(flash.render()), "the name was not shown"
    return True


@in_shell_session
async def late_session_update(harness: Harness) -> bool:
    from toad import messages

    tracker = harness.app.session_tracker
    updated: list[str] = []
    update_session = tracker.update_session

    def record_update(mode_name: str, **details):
        updated.append(mode_name)
        return update_session(mode_name, **details)

    tracker.update_session = record_update
    tracker.close_session(harness.app.screen.id)
    harness.conversation.post_message(messages.SessionUpdate(state="idle"))
    assert await harness.wait_for(lambda: updated, timeout=3), "no update"
    return True


@in_shell_session
async def permission_dropped(harness: Harness) -> bool:
    from toad.screens.permissions import PermissionsScreen

    future = harness.request_permission(diff=True)
    prompt = harness.conversation.prompt
    assert await harness.wait_for(lambda: prompt.request is not None), "no request"
    await harness.pilot.pause(0.2)
    # The screen opens only when the user asks for it
    await harness.pilot.press("shift+tab")
    assert await harness.wait_for(
        lambda: isinstance(harness.app.screen, PermissionsScreen)
    ), "no permissions screen"
    await harness.pilot.pause(0.5)
    future.cancel()
    await harness.pilot.press("a")
    await harness.pilot.pause(1)
    return True


@in_shell_session
async def unlisted_mode(harness: Harness) -> bool:
    from toad.acp import messages
    from toad.agent_options import parse_modes

    mode = parse_modes(
        {
            "currentModeId": "gone",
            "availableModes": [{"id": "listed", "name": "Listed"}],
        }
    )
    conversation = harness.conversation
    conversation.post_message(messages.SetOptions([mode]))
    assert await harness.wait_for(lambda: conversation.agent_options), "no modes"
    await harness.pilot.pause(0.3)
    return True


@in_shell_session
async def command_without_description(harness: Harness) -> bool:
    from toad.acp import messages

    harness.conversation.post_message(
        messages.AvailableCommandsUpdate([{"name": "x"}])
    )
    assert await harness.wait_for(
        lambda: any(
            command.command == "/x"
            for command in harness.conversation.prompt.slash_commands
        ),
        timeout=3,
    ), "no command"
    return True


@in_shell_session
async def tab_open_quote(harness: Harness) -> bool:
    prompt = harness.conversation.prompt
    prompt.shell_mode = True
    prompt.text = "echo 'a"
    prompt.focus()
    await harness.pilot.pause(0.3)
    assert prompt.prompt_text_area.has_focus, "the prompt is not focused"
    text_area = prompt.prompt_text_area
    assert text_area.cursor_at_end_of_text, "not at the end"
    completed: list[bool] = []
    tab_complete = text_area.action_tab_complete

    async def record_tab_complete() -> None:
        completed.append(True)
        await tab_complete()

    text_area.action_tab_complete = record_tab_complete
    await harness.pilot.press("tab")
    assert await harness.wait_for(lambda: completed, timeout=3), "no completion"
    assert prompt.text == "echo 'a", "the text changed"
    return True


@in_shell_session
async def no_options(harness: Harness) -> bool:
    future = harness.request_permission(options=[])
    prompt = harness.conversation.prompt
    assert await harness.wait_for(
        lambda: prompt._ask is not None or future.done()
    ), "no request"
    await harness.pilot.pause(0.5)
    await harness.pilot.press("enter")
    assert await harness.wait_for(future.done, timeout=3), "still pending"
    return True


@in_shell_session
async def damaged_history(harness: Harness) -> bool:
    path = harness.conversation.prompt_history.path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"input": "a"}\nbroken\n', "utf-8")
    conversation = harness.conversation
    assert conversation.prompt.prompt_text_area.has_focus, "the prompt is not focused"
    await harness.pilot.press("up")
    assert await harness.wait_for(
        lambda: conversation.prompt.text == "a", timeout=3
    ), "the undamaged entry was not shown"
    return True


# Turns that never end


async def _check_turn_ends(
    harness: Harness, confirm: Callable[[Any, Any], None], *steps: dict
) -> bool:
    """Check that a turn ends, or that only its own session is stuck."""
    received = harness.directory / "received"
    async with harness.start(harness.agent({"touch": str(received)}, *steps)):
        conversation = harness.conversation
        assert await harness.wait_for(lambda: conversation.agent_ready)
        # The agent may exit as soon as it gets the prompt
        process = conversation.agent._process
        await harness.prompt()
        assert await harness.wait_for(received.exists), "the agent got no prompt"
        if await harness.wait_for(lambda: conversation.turn == "client", timeout=6):
            return True
        confirm(conversation.agent, process)
        assert await harness.second_session_responds(), "other sessions are stuck"
        finish("fault", "the turn did not end")


@case
async def agent_exit(harness: Harness) -> bool:
    def confirm(agent, process) -> None:
        assert process.returncode == 0, "the agent did not exit"

    return await _check_turn_ends(harness, confirm, {"exit": 0})


@case
async def long_line(harness: Harness) -> bool:
    def confirm(agent, process) -> None:
        error = agent._agent_task.exception()
        assert isinstance(error, ValueError), "the reader did not fail"
        assert "exceed the limit" in str(error), "another error"

    return await _check_turn_ends(
        harness,
        confirm,
        {"fill": 11_000_000},
        {"response": {"stopReason": "end_turn"}},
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
        error = conversation.agent._agent_task.exception()
        assert isinstance(error, asyncio.InvalidStateError), "another error"
        functions = [frame.name for frame in traceback.extract_tb(error.__traceback__)]
        assert "_process_method_response" in functions, "failed elsewhere"
        assert await harness.second_session_responds(), "other sessions are stuck"
        finish("fault", "output after the response was lost")


@in_shell_session
async def double_enter(harness: Harness) -> bool:
    futures = [harness.request_permission() for _ in range(3)]
    prompt = harness.conversation.prompt
    assert await harness.wait_for(
        lambda: prompt._ask is not None and len(prompt.ask_queue) == 2
    ), "the requests were not queued"
    await harness.pilot.pause(0.5)
    # A request gets the keyboard only when the user moves to it
    await harness.pilot.press("shift+tab", "enter", "enter")
    await harness.pilot.pause(1)
    for _ in range(2):
        await harness.pilot.press("shift+tab", "enter")
        await harness.pilot.pause(0.6)
    answered = [future.done() for future in futures]
    for future in futures:
        if future.done():
            assert not future.cancelled(), "a request was cancelled"
            assert future.result().id == "allow", "the wrong answer"
    assert answered[0], "the first request was not answered"
    if all(answered):
        return True
    assert await harness.second_session_responds(), "other sessions are stuck"
    finish("fault", f"answered {answered}")


@case
async def shell_start(harness: Harness) -> bool:
    from toad import messages

    from toad.shell import Shell

    async with harness.start():
        conversation = harness.conversation
        errors: list[str] = []
        conversation.notify = lambda message, **kwargs: errors.append(message)
        # The first shell was a stub
        Shell.start = START_SHELL
        conversation._shell = None
        conversation.working_directory = str(harness.directory / "gone")
        conversation.post_message(messages.UserInputSubmitted("ls", shell=True))
        await asyncio.sleep(2)
        responded = asyncio.Event()
        conversation.call_later(responded.set)
        if await harness.wait_for(responded.is_set, timeout=5):
            assert errors, "the error was not shown"
            return True
        assert any("Unable to start shell" in error for error in errors), "no error"
        Shell.start = lambda self: self._ready_event.set()
        assert await harness.second_session_responds(), "other sessions are stuck"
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
        child = psutil.Process(int(pid_path.read_text()))
        assert "sleep" in child.name(), "not the child"
        await conversation.agent.stop()

        def stopped() -> bool:
            # False if the process id was reused
            if not child.is_running():
                return True
            with suppress(psutil.NoSuchProcess):
                return child.status() == psutil.STATUS_ZOMBIE
            return True

        if await harness.wait_for(stopped, timeout=6):
            return True
        # It may no longer be a child of this process
        with suppress(psutil.NoSuchProcess):
            child.kill()
        finish("fault", "a process outlived its agent")


# Approvals


@in_shell_session
async def typing_answers_permission(harness: Harness) -> bool:
    conversation = harness.conversation
    conversation.prompt.focus()
    await harness.pilot.press("h", "e", "l")
    future = harness.request_permission()
    assert await harness.wait_for(
        lambda: conversation.prompt._ask is not None
    ), "no request"
    await harness.pilot.pause(0.3)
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
    assert harness.conversation.cursor_offset != -1, "no block cursor"
    await harness.pilot.press("alt+down")
    await harness.pilot.pause(1)
    assert harness.conversation.cursor_offset == -1, "still a block cursor"
    await harness.fill(60)
    await harness.pilot.pause(1)
    if window.scroll_y == window.max_scroll_y:
        return True
    finish("fault", f"at {window.scroll_y} of {window.max_scroll_y}")


@in_shell_session
async def prune_moves_reader(harness: Harness) -> bool:
    conversation = harness.conversation
    window = conversation.window
    for _ in range(6):
        await harness.fill(380)
    first, *_, block, _last = conversation.contents.children
    window.scroll_to(y=block.virtual_region.y + 10, animate=False)
    await harness.pilot.pause(0.5)
    assert window.scroll_y < window.max_scroll_y, "did not scroll up"
    top = block.region.y
    for _ in range(3):
        await harness.fill(380)
    if block.is_attached and block.region.y == top:
        # Blocks must still be pruned for a reader at the end
        window.anchor()
        for _ in range(3):
            await harness.fill(380)
        assert not first.is_attached, "nothing was pruned"
        return True
    assert not first.is_attached, "nothing was pruned"
    finish("fault", f"a block moved from {top} to {block.region.y}")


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
    tool_call = harness.find(widget_id)
    assert tool_call.tool_call["status"] == "completed", "not updated"
    if tool_call.expanded:
        return True
    finish("fault", "an update collapsed the tool call")


@in_shell_session
async def prune_running_tool(harness: Harness) -> bool:
    await harness.fill(10)
    first = harness.conversation.contents.children[0]
    widget_id = harness.post_tool_call("tool", status="in_progress")
    await harness.pilot.pause(0.5)
    assert harness.find(widget_id) is not None, "no tool call"
    for _ in range(3):
        await harness.fill(1500)
    assert not first.is_attached, "nothing was pruned"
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

    harness.conversation.app.settings.set("tools.expand", "never")
    diff = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "b\n"}
    widget_id = harness.post_tool_call("tool", status="completed", content=[diff])
    await harness.pilot.pause(1)
    tool_call = harness.find(widget_id)
    assert not tool_call.expanded, "expanded by default"
    if not tool_call.query(DiffView):
        tool_call.expanded = True
        assert await harness.wait_for(lambda: tool_call.query(DiffView)), "no diff"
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
            from toad.widgets.prompt import InvokeFileSearch

            prompt = harness.conversation.prompt
            prompt.post_message(InvokeFileSearch())
            if not await harness.wait_for(lambda: scanned, timeout=2):
                prompt.path_search.refresh_paths()
            assert await harness.wait_for(lambda: scanned), "no scan for path search"
            assert scanned[0] == prompt.path_search.root, "scanned another directory"
            return True
        finish("fault", "scanned the project with no path search open")


@case
async def scan_ignores_cancel(harness: Harness) -> bool:
    import threading

    from toad import directory

    entered = threading.Event()
    release = threading.Event()
    scanned: list[Path] = []
    finished: list[Path] = []
    for name in "abc":
        (harness.project / name / name).mkdir(parents=True)
    scan_directory = directory.ScanJob._scan_directory

    def slow_scan(self, root, path_filter=None):
        scanned.append(root)
        entered.set()
        release.wait(20)
        result = scan_directory(self, root, path_filter)
        finished.append(root)
        return result

    directory.ScanJob._scan_directory = slow_scan
    task = asyncio.create_task(directory.scan(harness.project))
    assert await harness.wait_for(entered.is_set), "no scan"
    task.cancel()
    await asyncio.wait([task], timeout=3)
    stopped = task.done()
    count = len(scanned)
    release.set()
    await asyncio.wait([task], timeout=5)
    assert await harness.wait_for(lambda: len(finished) == len(scanned)), "no end"
    # The next job would start as soon as the event loop runs
    await asyncio.sleep(2)
    if stopped and task.cancelled() and len(scanned) == count:
        return True
    if task.done() and not task.cancelled():
        task.result()
    finish("fault", f"scanned {len(scanned) - count} more after it was cancelled")


START_SHELL: Any = None
"""The real `Shell.start`."""


def stub_side_effects() -> None:
    """Disable side effects on the desktop and network, and processes the case does not need."""
    from toad.app import ToadApp
    from toad.directory_watcher import DirectoryWatcher
    from toad.shell import Shell

    class Captured:
        async def wait(self) -> None:
            pass

    for method in ("set_process_title", "system_notify"):
        setattr(ToadApp, method, lambda *args, **kwargs: None)
    setattr(ToadApp, "copy_to_clipboard", lambda *args, **kwargs: None)
    setattr(ToadApp, "capture_event", lambda *args, **kwargs: Captured())
    setattr(DirectoryWatcher, "start", lambda self: None)
    global START_SHELL
    START_SHELL = Shell.start
    setattr(Shell, "start", lambda self: self._ready_event.set())


def main() -> None:
    name, directory = sys.argv[1], Path(sys.argv[2])
    for kind in ("CONFIG", "DATA", "STATE", "CACHE"):
        os.environ[f"XDG_{kind}_HOME"] = str(directory / kind.lower())
    stub_side_effects()
    try:
        passed = asyncio.run(CASES[name](Harness(directory)))
    except AssertionError as error:
        finish("invalid", str(error))
    except BaseException as error:
        # Workers wrap the original error
        if isinstance(original := getattr(error, "error", None), BaseException):
            error = original
        functions = tuple(
            frame.name
            for frame in traceback.extract_tb(error.__traceback__)
            if "/toad/" in frame.filename
        )
        finish("crash", type(error).__name__, functions)
    finish("ok" if passed else "invalid")


if __name__ == "__main__":
    main()
