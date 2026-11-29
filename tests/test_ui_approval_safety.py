"""A request for permission is answered only by an explicit action, and only once."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from toad.acp.agent import Agent
from toad.acp import messages as acp_messages
from toad.agent import AgentFail
from toad.screens.permissions import PermissionsScreen
from toad.widgets.question import Ask, Question

from test_ui_contract import TEXT_CONTENT, diff_content, drive, focus_request, request
from test_ui_contract import wait_for_diff
from test_ui_contract import project  # noqa: F401
from ui_support import PERMISSION_OPTIONS, make_app, wait_for

CONTENTS = [(TEXT_CONTENT, "execute"), (diff_content(), "edit")]


async def type_draft(pilot, text: str) -> None:
    for character in text:
        await pilot.press("space" if character == " " else character)
    await pilot.pause()


@pytest.mark.parametrize("content, kind", CONTENTS)
def test_typing_does_not_answer(project, content, kind):
    """A request that arrives while the user types gets none of the keys."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        await type_draft(pilot, "hel")
        future = request(conversation, content, kind)
        await wait_for(pilot, lambda: prompt.request is not None)
        # Longer than any delay in showing the request
        await pilot.pause(1.0)
        await type_draft(pilot, "aArR")
        await pilot.pause(0.5)
        assert not future.done()
        assert prompt.text == "helaArR"
        assert prompt.prompt_text_area.has_focus
        assert not isinstance(pilot.app.screen, PermissionsScreen)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("content, kind", CONTENTS)
def test_enter_on_an_empty_draft_does_not_answer(project, content, kind):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, content, kind)
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await pilot.pause(0.5)
        await pilot.press("enter", "enter")
        await pilot.pause(0.5)
        assert not future.done()
        assert not isinstance(pilot.app.screen, PermissionsScreen)

    drive(make_app(project, mode=None), steps)


def test_focus_prompt_keeps_the_draft_focused(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: prompt.request is not None)
        conversation.focus_prompt()
        prompt.focus()
        await pilot.pause(0.2)
        assert prompt.prompt_text_area.has_focus
        assert prompt.query_one("#text-prompt").display
        await pilot.press("a")
        await pilot.pause(0.2)
        assert not future.done() and prompt.text == "a"

    drive(make_app(project, mode=None), steps)


def test_escape_returns_to_the_draft(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        future = request(conversation, TEXT_CONTENT, "execute")
        question = prompt.query_one(Question)
        await focus_request(pilot, question)
        await pilot.press("escape")
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        await pilot.press("a")
        await pilot.pause(0.2)
        assert not future.done() and prompt.request is not None
        # Tab goes back and forth
        await pilot.press("shift+tab")
        await wait_for(pilot, lambda: question.has_focus)
        await pilot.press("shift+tab")
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        assert not future.done()

    drive(make_app(project, mode=None), steps)


def test_double_enter_answers_one_of_three(project):
    """The second enter does not reach the next request, which waits for its own tab."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        question = prompt.query_one(Question)
        futures = [request(conversation, TEXT_CONTENT, "execute") for _ in range(3)]
        await wait_for(pilot, lambda: len(prompt.ask_queue) == 2)
        await pilot.pause()
        assert "1 of 3" in str(question.border_title)
        await focus_request(pilot, question)
        await pilot.press("enter", "enter")
        await pilot.pause(0.8)
        assert [future.done() for future in futures] == [True, False, False]
        assert futures[0].result().id == "allow"
        # The next request is on display, without the keyboard
        assert prompt.request is not None and "1 of 2" in str(question.border_title)
        assert prompt.prompt_text_area.has_focus
        await pilot.press("enter", "a")
        await pilot.pause(0.5)
        assert [future.done() for future in futures] == [True, False, False]
        prompt.prompt_text_area.clear()
        for expected in ([True, True, False], [True, True, True]):
            await focus_request(pilot, question)
            await pilot.press("r")
            await pilot.pause(0.8)
            assert [future.done() for future in futures] == expected
        assert [future.result().id for future in futures] == ["allow", "reject", "reject"]
        assert prompt.request is None and not question.display

    drive(make_app(project, mode=None), steps)


def test_request_in_a_background_session_waits(project):
    async def steps(pilot) -> None:
        app = pilot.app
        background = app.screen.conversation
        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.screen.conversation is not background)
        foreground = app.screen.conversation
        await wait_for(pilot, lambda: foreground.prompt.prompt_text_area.has_focus)
        future = request(background, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: background.prompt.request is not None)
        await pilot.pause(0.5)
        await pilot.press("a", "enter", "shift+tab", "a", "enter")
        await pilot.pause(0.5)
        assert not future.done()
        assert foreground.prompt.request is None
        session = app.session_tracker.get_session(background.screen.id)
        assert session is not None and session.state == "asking"

    drive(make_app(project, mode=None), steps)


def test_no_answer_before_the_changes_are_shown(project, monkeypatch):
    shown = asyncio.Event()
    add_diff = PermissionsScreen.add_diff

    async def slow_add_diff(self, *args, **kwargs):
        await shown.wait()
        await add_diff(self, *args, **kwargs)

    monkeypatch.setattr(PermissionsScreen, "add_diff", slow_add_diff)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await pilot.pause()
        await pilot.press("shift+tab")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, PermissionsScreen))
        screen = pilot.app.screen
        await pilot.pause(0.3)
        assert not screen.ready
        await pilot.press("a", "A", "enter")
        await pilot.pause(0.8)
        assert not future.done() and pilot.app.screen is screen
        shown.set()
        await wait_for(pilot, lambda: screen.ready and screen.question.has_focus)
        await pilot.press("a")
        await wait_for(pilot, future.done)
        assert future.result().id == "allow"

    drive(make_app(project, mode=None), steps)


def test_decide_later_keeps_the_request_open(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, diff_content(), "edit")
        await wait_for_diff(pilot)
        await pilot.press("escape")
        await wait_for(
            pilot, lambda: not isinstance(pilot.app.screen, PermissionsScreen)
        )
        await pilot.pause(0.5)
        assert not future.done() and conversation.prompt.request is not None
        await wait_for_diff(pilot)
        await pilot.press("r")
        await wait_for(pilot, future.done)
        assert future.result().id == "reject"

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("content, kind", CONTENTS)
def test_agent_failure_cancels_open_requests(project, content, kind):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        futures = [request(conversation, content, kind) for _ in range(2)]
        if kind == "edit":
            await wait_for_diff(pilot)
        else:
            await focus_request(pilot, prompt.query_one(Question))
        conversation.post_message(AgentFail("gone"))
        await wait_for(pilot, lambda: all(future.done() for future in futures))
        assert [future.result() for future in futures] == [None, None]
        await wait_for(
            pilot, lambda: not isinstance(pilot.app.screen, PermissionsScreen)
        )
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        assert prompt.request is None and not prompt.query_one(Question).display
        # A late key answers nothing
        await pilot.press("shift+tab", "a")
        await pilot.pause(0.5)
        assert prompt.request is None

    drive(make_app(project, mode=None), steps)


def test_request_is_answered_once(project):
    """An answer that races a cancel, or another answer, is dropped."""

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        question = prompt.query_one(Question)
        answers: list[object] = []
        prompt.ask(Ask("Run?", PERMISSION_OPTIONS, callback=answers.append))
        await focus_request(pilot, question)
        prompt.cancel_requests()
        # The key and the click were already on their way
        question.action_select_kind("allow_once")
        question.action_select()
        await pilot.pause(0.5)
        assert answers == [None]

        ask = Ask("Run?", PERMISSION_OPTIONS, callback=answers.append)
        prompt.ask(ask)
        await focus_request(pilot, question)
        question.action_select_kind("reject_once")
        question.action_select_kind("allow_once")
        await pilot.pause()
        prompt.answer(ask.id, PERMISSION_OPTIONS[0])
        prompt.cancel_requests()
        await pilot.pause(0.5)
        assert answers == [None, PERMISSION_OPTIONS[2]]

        # An answer for another request is not applied to the one on display
        other = Ask("Other?", PERMISSION_OPTIONS, callback=answers.append)
        prompt.ask(other)
        await wait_for(pilot, lambda: prompt.request is other)
        prompt.answer(ask.id, PERMISSION_OPTIONS[0])
        await pilot.pause(0.5)
        assert len(answers) == 2 and prompt.request is other
        prompt.cancel_requests()

    drive(make_app(project, mode=None), steps)


def test_request_without_options_is_cancelled(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = asyncio.get_running_loop().create_future()
        conversation.post_message(
            acp_messages.RequestPermission(
                options=[],
                tool_call={"toolCallId": "call-1", "title": "Run", "content": TEXT_CONTENT},
                result_future=future,
            )
        )
        await wait_for(pilot, future.done)
        assert future.result() is None
        assert conversation.prompt.request is None

    drive(make_app(project, mode=None), steps)


# --- What the agent receives ----------------------------------------------------

WIRE_OPTIONS = [
    {"optionId": "yes-1", "name": "Allow", "kind": "allow_once"},
    {"optionId": "no-1", "name": "Reject", "kind": "reject_once"},
]
TOOL_CALL = {"toolCallId": "call-1", "title": "Run"}


class Target:
    """Stands in for the conversation, and holds the requests it was sent."""

    def __init__(self, accept: bool = True) -> None:
        self.accept = accept
        self.requests: list[acp_messages.RequestPermission] = []

    def post_message(self, message) -> bool:
        if isinstance(message, acp_messages.RequestPermission):
            self.requests.append(message)
        return self.accept

    def call_later(self, *args, **kwargs) -> None:
        pass


def make_agent(tmp_path: Path, target: Target) -> Agent:
    agent = Agent(tmp_path, {"name": "Fake", "run_command": {"*": "true"}}, None)
    agent._message_target = target
    return agent


def test_selected_answer_on_the_wire(tmp_path):
    async def run() -> dict:
        target = Target()
        agent = make_agent(tmp_path, target)
        task = asyncio.create_task(
            agent.rpc_request_permission("session", WIRE_OPTIONS, dict(TOOL_CALL))
        )
        await asyncio.sleep(0)
        (message,) = target.requests
        offered = [option["optionId"] for option in message.options]
        assert offered == ["yes-1", "no-1"]
        message.result_future.set_result(PERMISSION_OPTIONS[0]._replace(id="no-1"))
        return await task

    assert asyncio.run(run()) == {
        "outcome": {"outcome": "selected", "optionId": "no-1"}
    }


def test_cancelled_answer_on_the_wire(tmp_path):
    async def run() -> dict:
        target = Target()
        agent = make_agent(tmp_path, target)
        task = asyncio.create_task(
            agent.rpc_request_permission("session", WIRE_OPTIONS, dict(TOOL_CALL))
        )
        await asyncio.sleep(0)
        target.requests[0].result_future.set_result(None)
        return await task

    assert asyncio.run(run()) == {"outcome": {"outcome": "cancelled"}}


@pytest.mark.parametrize("options, accept", [([], True), (WIRE_OPTIONS, False)])
def test_request_that_cannot_be_shown_is_cancelled(tmp_path, options, accept):
    """No options, or no conversation to show them in."""

    async def run() -> dict:
        agent = make_agent(tmp_path, Target(accept))
        return await asyncio.wait_for(
            agent.rpc_request_permission("session", options, dict(TOOL_CALL)), 2
        )

    assert asyncio.run(run()) == {"outcome": {"outcome": "cancelled"}}


# --- Races found in review ------------------------------------------------------


def test_tab_in_shell_mode_leaves_the_request_alone(project):
    """Tab completes a path. It does not move to a request."""
    (project / "notes.txt").write_text("")

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        await type_draft(pilot, "!cat no")
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: prompt.request is not None)
        await pilot.pause(0.3)
        await pilot.press("tab")
        await wait_for(pilot, lambda: prompt.text.strip() == "cat notes.txt")
        assert prompt.prompt_text_area.has_focus
        prompt.prompt_text_area.agent_ready = True
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert not future.done()

    drive(make_app(project, mode=None), steps)


def test_tab_in_a_prompt_leaves_the_request_alone(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: prompt.request is not None)
        await pilot.pause(0.3)
        await pilot.press("tab", "a", "enter")
        await pilot.pause(0.5)
        assert not future.done()
        assert not prompt.query_one(Question).has_focus

    drive(make_app(project, mode=None), steps)


def test_two_presses_open_one_review(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        future = request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await pilot.pause()
        ask = conversation.prompt.request
        conversation.call_later(ask.review, ask)
        conversation.call_later(ask.review, ask)
        await wait_for(pilot, lambda: isinstance(app.screen, PermissionsScreen))
        await wait_for(pilot, lambda: app.screen.ready)
        screens = [s for s in app.screen_stack if isinstance(s, PermissionsScreen)]
        assert len(screens) == 1
        await pilot.press("a")
        await wait_for(pilot, future.done)
        # Counts at once, before the screen closes
        assert future.result().id == "allow"
        await wait_for(pilot, lambda: not isinstance(app.screen, PermissionsScreen))

    drive(make_app(project, mode=None), steps)


def test_agent_failure_with_a_review_in_the_background(project):
    """Requests are settled, and the screen the user is on stays."""

    async def steps(pilot) -> None:
        app = pilot.app
        background = app.screen.conversation
        background_mode = app.current_mode
        futures = [request(background, diff_content(), "edit") for _ in range(2)]
        await wait_for_diff(pilot)
        review = app.screen
        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.current_mode != background_mode)
        await pilot.pause(0.3)
        foreground = app.screen
        background.post_message(AgentFail("gone"))
        await wait_for(pilot, lambda: all(future.done() for future in futures))
        assert [future.result() for future in futures] == [None, None]
        await pilot.pause(0.5)
        assert app.screen is foreground
        # The review closes when its session is next on screen
        await app.switch_mode(background_mode)
        await wait_for(pilot, lambda: not isinstance(app.screen, PermissionsScreen))
        assert review not in app.screen_stack

    drive(make_app(project, mode=None), steps)


def test_request_during_a_cancel_is_cancelled(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        conversation._cancelling = True
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, future.done)
        assert future.result() is None and conversation.prompt.request is None
        # So is one that arrives after the cancelled turn has ended
        await conversation.agent_turn_over("cancelled")
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, future.done)
        assert future.result() is None
        # The next turn asks as usual
        conversation.send_prompt_to_agent("next")
        await wait_for(pilot, lambda: not conversation._cancelling)
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        assert not future.done()

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("content, kind", CONTENTS)
def test_dropped_request_leaves_no_card(project, content, kind):
    """The agent stops waiting, such as when it exits. No key is pressed."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        first = request(conversation, content, kind)
        second = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: len(prompt.ask_queue) == 1)
        if kind == "edit":
            await wait_for_diff(pilot)
        first.cancel()
        await wait_for(
            pilot, lambda: not isinstance(pilot.app.screen, PermissionsScreen)
        )
        await wait_for(
            pilot, lambda: prompt.request is not None and not prompt.ask_queue
        )
        await wait_for(pilot, lambda: prompt.request.options != [])
        assert not second.done()
        second.cancel()
        await wait_for(pilot, lambda: prompt.request is None)
        assert not prompt.query_one(Question).display

    drive(make_app(project, mode=None), steps)


def test_turn_end_cancels_a_request_left_open(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        future = request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await conversation.agent_turn_over("end_turn")
        await wait_for(pilot, future.done)
        assert future.result() is None

    drive(make_app(project, mode=None), steps)


def test_closing_a_session_settles_its_requests(project):
    async def steps(pilot) -> None:
        app = pilot.app
        first = app.screen.conversation
        first_mode = app.current_mode
        futures = [request(first, TEXT_CONTENT, "execute") for _ in range(2)]
        await wait_for(pilot, lambda: len(first.prompt.ask_queue) == 1)
        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.current_mode != first_mode)
        app.session_tracker.close_session(first_mode)
        await app.remove_mode(first_mode)
        await wait_for(pilot, lambda: all(future.done() for future in futures))
        assert [future.result() for future in futures] == [None, None]
        assert app.terminal_title_flash == 0

    drive(make_app(project, mode=None), steps)


def test_session_keeps_asking_while_requests_are_queued(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        prompt = conversation.prompt
        for _ in range(2):
            request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: len(prompt.ask_queue) == 1)
        await focus_request(pilot, prompt.query_one(Question))
        await pilot.press("a")
        await wait_for(pilot, lambda: prompt.request is not None and not prompt.ask_queue)
        await pilot.pause(0.2)
        session = app.session_tracker.get_session(conversation.screen.id)
        assert session.state == "asking"
        await focus_request(pilot, prompt.query_one(Question))
        await pilot.press("a")
        await wait_for(pilot, lambda: session.state == "busy")

    drive(make_app(project, mode=None), steps)


def test_reject_from_the_card_reaches_the_agent(project, tmp_path):
    """The option the user chose is the option id the agent receives."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        agent = make_agent(tmp_path, conversation)
        task = asyncio.create_task(
            agent.rpc_request_permission(
                "session", WIRE_OPTIONS, {**TOOL_CALL, "content": TEXT_CONTENT}
            )
        )
        question = conversation.prompt.query_one(Question)
        await focus_request(pilot, question)
        await pilot.press("r")
        assert await asyncio.wait_for(task, 5) == {
            "outcome": {"outcome": "selected", "optionId": "no-1"}
        }

    drive(make_app(project, mode=None), steps)


def test_file_scan_survives_a_closed_session(project):
    """The scan's workers end without an error when their widgets are gone."""
    from toad.widgets.path_search import FuzzyPathOptionList

    async def steps(pilot) -> None:
        path_search = pilot.app.screen.conversation.prompt.path_search
        await path_search.query_one(FuzzyPathOptionList).remove()
        path_search._update_paths(["a.py"])
        path_search.watch_paths([project / "a.py"])
        path_search.refresh_paths()
        await pilot.pause(0.5)
        assert pilot.app.is_running and pilot.app.return_code is None

    drive(make_app(project, mode=None), steps)
