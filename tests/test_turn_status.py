"""Session titles from the agent, and the line that shows what it is doing."""

from __future__ import annotations

import asyncio
import json

import pytest

from toad.acp import messages as acp_messages
from toad.acp.agent import MAX_TITLE_LENGTH, Agent
from toad.acp.messages import SessionTitle
from toad.answer import Answer
from toad.db import DB
from toad.session_tracker import DEFAULT_TITLE
from toad.widgets import turn_status
from toad.widgets.conversation import Loading
from toad.widgets.turn_status import format_elapsed

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_prompt_keys import type_text, with_agent
from ui_support import make_app, wait_for


class Recorder(Target):
    def __init__(self) -> None:
        super().__init__()
        self.titles: list[str] = []

    def post_message(self, message) -> bool:
        if isinstance(message, SessionTitle):
            self.titles.append(message.title)
        return True


# --- Titles from the agent --------------------------------------------------------


@pytest.mark.parametrize(
    "update, expected",
    [
        ({"title": "Fix the tests"}, ["Fix the tests"]),
        ({"title": None}, [""]),
        # A partial update, such as Codex sends
        ({"_meta": {"codex": {}}}, []),
        ({"title": 1}, []),
        ({"title": " two\nlines\x1b[1m "}, ["two lines [1m"]),
        ({"title": "x" * 1000}, ["x" * MAX_TITLE_LENGTH]),
    ],
)
def test_title_on_the_wire(tmp_path, update, expected):
    agent = make_agent(tmp_path, target := Recorder())
    agent.rpc_session_update("s", {"sessionUpdate": "session_info_update", **update})
    assert target.titles == expected


@pytest.fixture
def database(tmp_path, monkeypatch) -> DB:
    monkeypatch.setattr("toad.paths.get_state", lambda: tmp_path)
    db = DB()
    asyncio.run(db.create())
    return db


async def new_session(db: DB, agent: Agent) -> None:
    agent.session_pk = await db.session_new(
        DEFAULT_TITLE, "Fake", "fake", "s", meta={"cwd": "/"}
    )


async def get_title(db: DB, agent: Agent) -> str:
    session = await db.session_get(agent.session_pk)
    return session["title"]


def test_title_is_stored(tmp_path, database):
    async def run() -> None:
        agent = make_agent(tmp_path, Recorder())
        await new_session(database, agent)
        assert await agent.set_session_title("Fix the tests")
        assert await get_title(database, agent) == "Fix the tests"
        assert await agent.set_session_title("")
        assert await get_title(database, agent) == DEFAULT_TITLE

    asyncio.run(run())


def test_name_from_the_user_is_kept(tmp_path, database):
    async def run() -> None:
        agent = make_agent(tmp_path, Recorder())
        await new_session(database, agent)
        await agent.set_session_name("Mine")
        assert not await agent.set_session_title("Fix the tests")
        assert await get_title(database, agent) == "Mine"
        session = await database.session_get(agent.session_pk)
        assert json.loads(session["meta_json"]) == {"cwd": "/", "title_from": "user"}

        # Also when the session is resumed
        resumed = make_agent(tmp_path, Recorder())
        resumed.session_pk, resumed.session_id = agent.session_pk, "s"

        def send(request) -> None:
            from toad.acp.api import API

            asyncio.get_running_loop().call_soon(
                API.process_response,
                {"jsonrpc": "2.0", "id": request.body["id"], "result": {}},
            )

        resumed.send = send
        await resumed.acp_load_session()
        assert not await resumed.set_session_title("Fix the tests")
        assert await get_title(database, resumed) == "Mine"

    asyncio.run(run())


def test_name_from_before_titles_were_marked_is_kept(tmp_path, database):
    async def run() -> None:
        agent = make_agent(tmp_path, Recorder())
        agent.session_pk = await database.session_new("Mine", "Fake", "fake", "s")
        assert not await agent.set_session_title("")
        assert await get_title(database, agent) == "Mine"

    asyncio.run(run())


def test_name_from_another_tab_is_kept(tmp_path, database):
    async def run() -> None:
        agent = make_agent(tmp_path, Recorder())
        await new_session(database, agent)
        assert await agent.set_session_title("Fix the tests")
        other = make_agent(tmp_path, Recorder())
        other.session_pk = agent.session_pk
        assert await other.set_session_name("Mine")
        assert not await agent.set_session_title("Fix more tests")
        assert await get_title(database, agent) == "Mine"

    asyncio.run(run())


@pytest.mark.parametrize("named", [False, True])
def test_title_while_the_record_is_made(tmp_path, database, monkeypatch, named):
    async def run() -> None:
        from toad.acp.api import API

        agent = make_agent(tmp_path, Recorder())
        agent.agent_capabilities = {"loadSession": True}
        agent._agent_data["identity"] = "fake"

        def send(request) -> None:
            asyncio.get_running_loop().call_soon(
                API.process_response,
                {"jsonrpc": "2.0", "id": request.body["id"], "result": {"sessionId": "s"}},
            )

        agent.send = send
        new = DB.session_new

        async def session_new(self, *args, **kwargs):
            assert await agent.set_session_title("Fix the tests")
            if named:
                await agent.set_session_name("Mine")
            return await new(self, *args, **kwargs)

        monkeypatch.setattr(DB, "session_new", session_new)
        await agent.acp_new_session()
        expected = "Mine" if named else "Fix the tests"
        assert await get_title(database, agent) == expected
        assert await agent.set_session_title("Next") is not named

    asyncio.run(run())


def test_resumed_session_starts_with_its_title(project):
    async def steps(pilot) -> None:
        app = pilot.app
        pk = await DB().session_new(
            "Fix\nthe tests",
            "Fake",
            "fake",
            "s",
            meta={"agent_data": {"name": "Fake", "identity": "fake", "run_command": {}}},
        )
        app.launch_agent("fake", agent_session_id="s", session_pk=pk)

        def resumed() -> bool:
            # The name of the agent is set when it has started
            sessions = app.session_tracker.ordered_sessions
            return len(sessions) == 2 and sessions[1].subtitle == "Fake"

        await wait_for(pilot, resumed)
        details = app.session_tracker.ordered_sessions[1]
        assert details.title == "Fix the tests"

    drive(make_app(project, mode=None), steps)


def test_title_is_shown_in_the_tab(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        applied = True

        async def set_session_title(title: str) -> bool:
            return applied

        agent.set_session_title = set_session_title
        tracker = pilot.app.session_tracker
        details = tracker.get_session(pilot.app.screen.id)
        for title, expected in (
            ("Fix [b]the tests", "Fix [b]the tests"),
            ("", DEFAULT_TITLE),
            ("y" * 90, "y" * 90),
        ):
            conversation.post_message(SessionTitle(title))
            await wait_for(pilot, lambda: details.title == expected)
        applied = False
        conversation.post_message(SessionTitle("Not this"))
        await pilot.pause(0.2)
        assert details.title == "y" * 90
        # A long title leaves room for the other tabs
        await wait_for(pilot, lambda: "y" * 39 + "…" in screen_text(pilot.app))

    drive(make_app(project, mode=None, ui={"sessions-bar": "always"}), steps)


# --- The line ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds, expected",
    [(0, "0s"), (59.9, "59s"), (65, "1m 05s"), (3600, "1h 00m 00s")],
)
def test_format_elapsed(seconds, expected):
    assert format_elapsed(seconds) == expected


def tool_call(id: str, title: object = "Tool", status: str | None = None):
    call = {"sessionUpdate": "tool_call", "toolCallId": id, "title": title}
    if status is not None:
        call["status"] = status
    return acp_messages.ToolCall(call)


def test_line_follows_the_turn(project, monkeypatch):
    clock = 100.0
    monkeypatch.setattr(turn_status, "monotonic", lambda: clock)

    async def steps(pilot) -> None:
        nonlocal clock
        conversation, agent = await with_agent(pilot)
        line = conversation.turn_status

        def text() -> str:
            return str(line.render())

        assert not line.display
        # A call that is replayed from an earlier session is not running
        conversation.post_message(tool_call("old", "Old", "in_progress"))
        await pilot.pause()
        await type_text(pilot, "hi")
        await pilot.press("enter")
        await wait_for(pilot, lambda: line.display)
        assert not conversation.query(Loading)
        assert text() == "Working  0s · esc to stop"
        clock += 65
        # The call that started last, of those that still run
        for call, expected in (
            (tool_call("a", "Read [b]\nfile", "in_progress"), "Read [b] file"),
            (tool_call("b", "Run tests", "in_progress"), "Run tests"),
            # A call that waits for another
            (tool_call("c", "Waits"), "Run tests"),
            (tool_call("b", "Run tests", "completed"), "Read [b] file"),
            (tool_call("a", "Read", "completed"), "Waits"),
            # The call that started last, which was announced first
            (tool_call("d", "Lint", "in_progress"), "Lint"),
            (tool_call("c", "Waits", "in_progress"), "Waits"),
            (tool_call("d", "Lint", "completed"), "Waits"),
            (tool_call("c", "Waits", "completed"), "Working"),
            (tool_call("a", "Read", "failed"), "Working"),
        ):
            conversation.post_message(call)
            await wait_for(pilot, lambda: text().startswith(expected))
        assert text() == "Working  1m 05s · esc to stop"
        conversation.post_message(tool_call("c", "z" * 300, "in_progress"))
        await wait_for(pilot, lambda: "z…  1m 05s · esc to stop" in text())
        assert line.render().cell_length == line.content_size.width
        assert line.size.height == 1
        await pilot.press("escape")
        await wait_for(pilot, lambda: text() == "Stopping  1m 05s")
        agent.finish.set()
        await wait_for(pilot, lambda: not line.display)
        # The next turn starts again
        await type_text(pilot, "hi")
        await pilot.press("enter")
        await wait_for(pilot, lambda: line.display)
        assert text() == "Working  0s · esc to stop"

    drive(make_app(project, mode=None), steps)


def test_line_while_the_agent_waits_for_an_answer(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "hi")
        await pilot.press("enter")
        line = conversation.turn_status
        await wait_for(pilot, lambda: line.display)
        future = asyncio.get_running_loop().create_future()
        conversation.request_permissions(
            future,
            [Answer("Allow", "allow", "allow_once")],
            {"toolCallId": "a", "title": "Run"},
        )
        await wait_for(pilot, lambda: line.asking)
        assert str(line.render()).startswith("Waiting for your answer")
        assert "esc" not in str(line.render())
        future.cancel()
        await wait_for(pilot, lambda: not line.asking)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("value", ["quotes", "pulse"])
def test_animations_replace_the_line(project, value):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "hi")
        await pilot.press("enter")
        await wait_for(pilot, lambda: conversation.turn == "agent")
        await wait_for(pilot, lambda: len(conversation.query(Loading)) == 1)
        assert not conversation.turn_status.display
        # A change is for the next turn, so there is one of them
        pilot.app.settings.set("ui.throbber", "status")
        await pilot.pause(0.2)
        assert len(conversation.query(Loading)) == 1
        assert not conversation.turn_status.display
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")
        await type_text(pilot, "hi")
        await pilot.press("enter")
        await wait_for(pilot, lambda: conversation.turn_status.display)
        assert not conversation.query(Loading)

    drive(make_app(project, mode=None, ui={"throbber": value}), steps)
