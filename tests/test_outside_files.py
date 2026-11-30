"""The user is asked before an agent uses a file outside of the project."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from toad import jsonrpc
from toad.acp import agent as acp_agent
from toad.widgets.question import Question

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import drive, focus_request, screen_text, wait_for_diff
from test_ui_contract import project  # noqa: F401
from ui_support import PERMISSION_OPTIONS, make_app, wait_for

ALLOW, _, REJECT, _ = PERMISSION_OPTIONS


@pytest.fixture
def outside(tmp_path) -> Path:
    path = tmp_path.resolve() / "outside"
    path.mkdir()
    (path / "secret.txt").write_text("secret")
    return path


def read(agent, path) -> asyncio.Task:
    return asyncio.create_task(agent.rpc_read_text_file("session", str(path)))


def write(agent, path, text: str = "new") -> asyncio.Task:
    return asyncio.create_task(agent.rpc_write_text_file("session", str(path), text))


def run_agent(project, steps) -> None:
    async def run() -> None:
        target = Target()
        await asyncio.wait_for(steps(make_agent(project, target), target), 10)

    asyncio.run(run())


def test_files_inside_the_project_do_not_ask(project):
    (project / "link.py").symlink_to(project / "src" / "main.py")

    async def steps(agent, target) -> None:
        for path in ("src/main.py", project / "src" / "main.py", "link.py"):
            assert await read(agent, path) == {"content": "x = 1\n"}
        assert await read(agent, "src/../src/main.py") == {"content": "x = 1\n"}
        assert await read(agent, "missing.py") == {"content": ""}
        await write(agent, "src/main.py", "y")
        await write(agent, "src/new.py", "new")
        assert (project / "src" / "main.py").read_text() == "y"
        assert (project / "src" / "new.py").read_text() == "new"
        assert target.requests == []

    run_agent(project, steps)


def test_a_project_behind_a_symlink_does_not_ask(project, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(project)

    async def steps(agent, target) -> None:
        assert await read(agent, alias / "src" / "main.py") == {"content": "x = 1\n"}
        assert await read(agent, project / "src/main.py") == {"content": "x = 1\n"}
        assert target.requests == []

    run_agent(alias, steps)


PATHS = ["../outside/secret.txt", "{outside}/secret.txt", "link/secret.txt", "file.txt"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("answer", [ALLOW, REJECT, None])
def test_files_outside_the_project_ask(project, outside, path, answer):
    (project / "link").symlink_to(outside)
    (project / "file.txt").symlink_to(outside / "secret.txt")
    path = path.format(outside=outside)
    secret = outside / "secret.txt"

    async def steps(agent, target) -> None:
        for use in (read, write):
            target.requests.clear()
            task = use(agent, path)
            await asyncio.sleep(0.05)
            (message,) = target.requests
            assert str(secret) in message.tool_call["title"]
            assert secret.read_text() == "secret" and not task.done()
            kinds = [option["kind"] for option in message.options]
            assert kinds == ["allow_once", "reject_once"]
            message.result_future.set_result(answer)
            if answer is ALLOW:
                result = await task
                assert use is write or result == {"content": "secret"}
            else:
                with pytest.raises(jsonrpc.JSONRPCError):
                    await task
        assert secret.read_text() == ("new" if answer is ALLOW else "secret")

    run_agent(project, steps)


def test_each_use_asks(project, outside):
    async def steps(agent, target) -> None:
        for count in (1, 2):
            task = read(agent, outside / "secret.txt")
            await asyncio.sleep(0.05)
            assert len(target.requests) == count
            target.requests[-1].result_future.set_result(ALLOW)
            await task

    run_agent(project, steps)


def test_a_new_file_outside_asks_and_is_created(project, outside):
    async def steps(agent, target) -> None:
        task = write(agent, outside / "new.txt")
        await asyncio.sleep(0.05)
        (message,) = target.requests
        assert "oldText" not in message.tool_call["content"][0]
        assert not (outside / "new.txt").exists()
        message.result_future.set_result(ALLOW)
        await task
        assert (outside / "new.txt").read_text() == "new"

    run_agent(project, steps)


@pytest.mark.parametrize("use", [read, write])
def test_path_swapped_while_the_request_is_open(project, outside, use):
    """Approval of one file is not approval of the file a symlink now leads to."""
    other = outside.parent / "other"
    other.mkdir()
    (other / "secret.txt").write_text("other")

    async def steps(agent, target) -> None:
        task = use(agent, outside / "secret.txt")
        await asyncio.sleep(0.05)
        outside.rename(outside.parent / "moved")
        outside.symlink_to(other)
        target.requests[0].result_future.set_result(ALLOW)
        with pytest.raises(jsonrpc.JSONRPCError, match="changed"):
            await task
        assert (other / "secret.txt").read_text() == "other"

    run_agent(project, steps)


def test_file_swapped_after_it_is_resolved_is_not_followed(project, outside, monkeypatch):
    (project / "file.txt").write_text("inside")
    resolve_path = acp_agent.files.resolve_path

    def swap(root: Path, path: str):
        resolved = resolve_path(root, path)
        (project / "file.txt").unlink()
        (project / "file.txt").symlink_to(outside / "secret.txt")
        return resolved

    monkeypatch.setattr(acp_agent.files, "resolve_path", swap)

    async def steps(agent, target) -> None:
        assert await read(agent, "file.txt") == {"content": ""}
        (project / "file.txt").unlink()
        (project / "file.txt").write_text("inside")
        with pytest.raises(OSError):
            await write(agent, "file.txt")
        assert (outside / "secret.txt").read_text() == "secret"

    run_agent(project, steps)


@pytest.mark.parametrize("use", [read, write])
@pytest.mark.parametrize("is_outside", [False, True])
def test_parent_swapped_after_it_is_resolved_is_not_followed(
    project, outside, monkeypatch, use, is_outside
):
    """Nothing is opened through a directory that became a symlink."""
    other = outside.parent / "other"
    other.mkdir()
    (other / "main.py").write_text("other")
    (outside / "main.py").write_text("outside")
    parent = outside if is_outside else project / "src"
    resolve_path = acp_agent.files.resolve_path
    resolved = 0

    def swap(root: Path, path: str):
        nonlocal resolved
        resolved += 1
        result = resolve_path(root, path)
        if resolved == (2 if is_outside else 1):
            parent.rename(outside.parent / "moved")
            parent.symlink_to(other)
        return result

    monkeypatch.setattr(acp_agent.files, "resolve_path", swap)

    async def steps(agent, target) -> None:
        task = use(agent, parent / "main.py")
        if is_outside:
            await asyncio.sleep(0.05)
            target.requests[0].result_future.set_result(ALLOW)
        if use is read:
            assert await task == {"content": ""}
        else:
            with pytest.raises(OSError):
                await task
        assert (other / "main.py").read_text() == "other"

    run_agent(project, steps)


@pytest.fixture
def opened(monkeypatch) -> list:
    """Paths that were opened."""
    paths: list[Path] = []
    _open = acp_agent.files._open

    def record(path: Path, flags: int) -> int:
        paths.append(path)
        return _open(path, flags)

    monkeypatch.setattr(acp_agent.files, "_open", record)
    return paths


@pytest.mark.parametrize("use", [read, write])
@pytest.mark.parametrize("answer, accept", [(REJECT, True), (None, True), (None, False)])
def test_nothing_is_opened_without_approval(
    project, outside, opened, use, answer, accept
):
    async def steps(agent, target) -> None:
        target.accept = accept
        task = use(agent, outside / "secret.txt")
        await asyncio.sleep(0.05)
        assert opened == []
        if accept:
            target.requests[0].result_future.set_result(answer)
        with pytest.raises(jsonrpc.JSONRPCError):
            await task
        assert opened == []

    run_agent(project, steps)


def test_review_shows_the_text_that_would_be_replaced(project, outside, opened):
    """It is read when the user opens the review, and not before."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = write(make_agent(project, conversation), outside / "secret.txt")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await pilot.pause(0.3)
        assert opened == []
        await wait_for_diff(pilot)
        assert opened == [outside / "secret.txt"]
        assert "secret" in screen_text(pilot.app).replace("secret.txt", "")
        await pilot.press("r")
        with pytest.raises(jsonrpc.JSONRPCError, match="refused"):
            await asyncio.wait_for(task, 5)

    drive(make_app(project, mode=None), steps)


def test_the_checked_path_is_shown(project, outside):
    """The directory is a symlink while the request is drawn."""
    other = outside.parent / "other"
    other.mkdir()

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = write(make_agent(project, conversation), outside / "secret.txt")
        await asyncio.sleep(0)
        outside.rename(outside.parent / "moved")
        outside.symlink_to(other)
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for_diff(pilot)
        prompt = pilot.app.screen.navigator.options[0].prompt
        assert str(outside / "secret.txt") in str(prompt)
        await pilot.press("r")
        with pytest.raises(jsonrpc.JSONRPCError):
            await asyncio.wait_for(task, 5)

    drive(make_app(project, mode=None), steps)


def test_request_that_cannot_be_shown_is_refused(project, outside):
    async def steps(agent, target) -> None:
        target.accept = False
        with pytest.raises(jsonrpc.JSONRPCError):
            await read(agent, outside / "secret.txt")
        with pytest.raises(jsonrpc.JSONRPCError):
            await write(agent, outside / "secret.txt")
        assert (outside / "secret.txt").read_text() == "secret"

    run_agent(project, steps)


def test_path_that_cannot_be_resolved_is_refused(project):
    (project / "loop").symlink_to(project / "loop")

    async def steps(agent, target) -> None:
        for path in ("loop", "a\0b"):
            for use in (read, write):
                with pytest.raises(jsonrpc.JSONRPCError):
                    await use(agent, path)
        assert target.requests == []

    run_agent(project, steps)


def test_a_fifo_does_not_stop_the_app(project):
    os.mkfifo(project / "fifo")

    async def steps(agent, target) -> None:
        assert await read(agent, "fifo") == {"content": ""}
        with pytest.raises(OSError):
            await write(agent, "fifo")

    run_agent(project, steps)


def test_a_shorter_write_replaces_the_file(project):
    async def steps(agent, target) -> None:
        await write(agent, "src/main.py", "a")
        assert (project / "src" / "main.py").read_text() == "a"

    run_agent(project, steps)


def test_preview_of_a_file_that_would_be_replaced(outside, monkeypatch):
    preview = acp_agent.files.read_preview
    assert preview(outside / "secret.txt") == "secret"
    assert preview(outside / "missing.txt") is None
    # These are not mistaken for a new file
    assert "can not be shown" in preview(outside)
    monkeypatch.setattr(acp_agent.files, "MAX_PREVIEW_BYTES", 3)
    assert "larger than 3 bytes" in preview(outside / "secret.txt")


def test_refusal_on_the_wire(project, outside):
    """The agent gets an error, and not an empty file."""

    async def steps(agent, target) -> None:
        call = asyncio.create_task(
            agent.server.call(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "fs/read_text_file",
                    "params": {"sessionId": "s", "path": str(outside / "secret.txt")},
                }
            )
        )
        await asyncio.sleep(0.05)
        target.requests[0].result_future.set_result(REJECT)
        response = await call
        assert response["id"] == 7 and "refused" in response["error"]["message"]

    run_agent(project, steps)


def test_read_on_screen(project, outside):
    """The card shows the full path, and a key answers it."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = read(make_agent(project, conversation), "../outside/secret.txt")
        question = conversation.prompt.query_one(Question)
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        assert str(outside / "secret.txt") in conversation.prompt.request.question
        await focus_request(pilot, question)
        await pilot.press("a")
        assert await asyncio.wait_for(task, 5) == {"content": "secret"}

    drive(make_app(project, mode=None), steps)


def test_write_on_screen(project, outside):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = write(make_agent(project, conversation), "../outside/secret.txt")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for_diff(pilot)
        assert "outside project" in screen_text(pilot.app)
        await pilot.press("a")
        await asyncio.wait_for(task, 5)
        assert (outside / "secret.txt").read_text() == "new"

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("use", [read, write])
def test_cancelling_the_turn_refuses(project, outside, use):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = use(make_agent(project, conversation), outside / "secret.txt")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        conversation.prompt.cancel_requests()
        with pytest.raises(jsonrpc.JSONRPCError, match="cancelled"):
            await asyncio.wait_for(task, 5)
        assert (outside / "secret.txt").read_text() == "secret"

    drive(make_app(project, mode=None), steps)


def test_agent_exit_removes_the_request(project, outside):
    """The agent's reader cancels its calls when it exits."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        task = write(make_agent(project, conversation), outside / "secret.txt")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        task.cancel()
        await wait_for(pilot, lambda: conversation.prompt.request is None)
        assert (outside / "secret.txt").read_text() == "secret"

    drive(make_app(project, mode=None), steps)
