"""Enter, escape, and ctrl+c in the prompt, and the keys of the sessions screen."""

from __future__ import annotations

import pytest

from toad import messages
from toad.screens.main import MainScreen
from toad.screens.sessions import SessionsScreen
from toad.screens.store import StoreScreen
from toad.widgets.conversation import Conversation

from test_ui_contract import drive
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for

# Keys that do not arrive in Terminal.app, or in tmux with its default settings
UNSAFE_KEYS = {
    "ctrl+left_square_bracket",
    "ctrl+right_square_bracket",
    "ctrl+h",
    "ctrl+i",
    "ctrl+m",
    "f20",
}


class FakeAgent:
    """An agent whose turn ends when the test says so."""

    def __init__(self) -> None:
        import asyncio

        self.prompts: list[str] = []
        self.cancels = 0
        self.finish = asyncio.Event()

    async def send_prompt(self, prompt: str) -> str:
        self.prompts.append(prompt)
        await self.finish.wait()
        self.finish.clear()
        return "end_turn"

    async def cancel(self) -> bool:
        self.cancels += 1
        return True

    async def stop(self) -> None:
        pass

    def get_info(self):
        from textual.content import Content

        return Content("Fake")


async def with_agent(pilot) -> tuple[Conversation, FakeAgent]:
    conversation = pilot.app.screen.conversation
    await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
    agent = FakeAgent()
    conversation.agent = agent
    conversation.agent_ready = True
    await pilot.pause()
    return conversation, agent


async def type_text(pilot, text: str) -> None:
    for character in text:
        await pilot.press("space" if character == " " else character)
    await pilot.pause()


def record_submissions(conversation: Conversation) -> list[tuple[str, bool]]:
    """Record what the prompt submits, without running it."""
    submitted: list[tuple[str, bool]] = []
    text_area = conversation.prompt.prompt_text_area
    post_message = text_area.post_message

    def record(message) -> bool:
        if isinstance(message, messages.UserInputSubmitted):
            submitted.append((message.body, message.shell))
            return True
        return post_message(message)

    text_area.post_message = record
    text_area.agent_ready = True
    return submitted


# --- Enter ------------------------------------------------------------------------


@pytest.mark.parametrize("draft", ["line one\nline two", "what does ```x``` do"])
def test_enter_sends_a_multi_line_draft(project, draft):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        submitted = record_submissions(conversation)
        prompt.prompt_text_area.insert(draft)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert submitted == [(draft, False)]
        assert prompt.text == ""

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("key", ["ctrl+j", "shift+enter"])
def test_newline_keys_never_send(project, key):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        submitted = record_submissions(conversation)
        await type_text(pilot, "one")
        await pilot.press(key)
        await type_text(pilot, "two")
        await pilot.press(key)
        await pilot.pause()
        assert prompt.text == "one\ntwo\n"
        assert submitted == []
        await pilot.press("enter")
        await pilot.pause()
        assert submitted == [("one\ntwo\n", False)]

    drive(make_app(project, mode=None), steps)


def test_enter_on_an_empty_draft_sends_nothing(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await pilot.press("enter")
        await type_text(pilot, "  ")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert agent.prompts == [] and conversation.turn is None

    drive(make_app(project, mode=None), steps)


# --- One prompt at a time ---------------------------------------------------------


def test_enter_during_a_turn_keeps_the_draft(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        await type_text(pilot, "second")
        await pilot.press("enter", "enter")
        await pilot.pause(0.3)
        assert agent.prompts == ["first"]
        assert prompt.text == "second"
        # The turn ends, and the same draft is sent with the next enter
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first", "second"])
        assert prompt.text == ""
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_two_fast_prompts_send_one(project):
    """The second is refused before the first has reached the agent."""

    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        text_area = prompt.prompt_text_area
        text_area.insert("first")
        text_area.action_submit()
        text_area.insert("second")
        text_area.action_submit()
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        await pilot.pause(0.3)
        assert agent.prompts == ["first"] and prompt.text == "second"
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_draft_is_kept_between_a_cancel_and_the_end_of_the_turn(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        await pilot.press("escape")
        await wait_for(pilot, lambda: agent.cancels == 1)
        # The agent has not answered the prompt yet
        await type_text(pilot, "second")
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert agent.prompts == ["first"] and prompt.text == "second"
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first", "second"])
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_shell_command_and_toad_command_run_during_a_turn(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        submitted = record_submissions(conversation)
        await type_text(pilot, "!ls")
        await pilot.press("enter")
        conversation.prompt.shell_mode = False
        conversation.prompt.prompt_text_area.insert("/toad:about")
        await pilot.press("enter")
        await pilot.pause()
        assert submitted == [("ls", True), ("/toad:about", False)]
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


# --- Escape -----------------------------------------------------------------------


def test_one_escape_stops_the_turn(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "go")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["go"])
        await pilot.press("escape")
        await wait_for(pilot, lambda: agent.cancels == 1)
        # More presses do not send it again
        await pilot.press("escape", "escape")
        await pilot.pause(0.3)
        assert agent.cancels == 1
        assert conversation.turn == "agent"
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_escape_leaves_shell_mode_before_it_stops_the_turn(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        await type_text(pilot, "go")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["go"])
        await type_text(pilot, "!ls")
        assert prompt.shell_mode
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert not prompt.shell_mode and agent.cancels == 0
        await pilot.press("escape")
        await wait_for(pilot, lambda: agent.cancels == 1)
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_escape_with_no_turn_does_nothing(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "draft")
        await pilot.press("escape")
        await pilot.pause(0.2)
        assert agent.cancels == 0 and conversation.prompt.text == "draft"

    drive(make_app(project, mode=None), steps)


# --- Ctrl+C -----------------------------------------------------------------------


def test_ctrl_c_copies_a_selection(project, monkeypatch):
    copied: list[str] = []

    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        monkeypatch.setattr(
            type(pilot.app), "copy_to_clipboard", lambda self, text: copied.append(text)
        )
        await type_text(pilot, "copy me")
        conversation.prompt.prompt_text_area.select_all()
        await pilot.press("ctrl+c")
        await pilot.pause(0.2)
        assert copied == ["copy me"]
        assert conversation.prompt.text == "copy me"

    drive(make_app(project, mode=None), steps)


def test_ctrl_c_stops_the_turn_then_clears_the_draft(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        await type_text(pilot, "go")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["go"])
        await type_text(pilot, "next idea")
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: agent.cancels == 1)
        assert prompt.text == "next idea"
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: prompt.text == "")
        assert pilot.app.is_running
        # Up brings the draft back
        await pilot.press("up")
        await wait_for(pilot, lambda: prompt.text == "next idea")

    drive(make_app(project, mode=None), steps)


def test_ctrl_c_asks_before_it_quits(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation, agent = await with_agent(pilot)
        exits: list[bool] = []
        app.exit = lambda *args, **kwargs: exits.append(True)
        await pilot.press("ctrl+c")
        await pilot.pause(0.2)
        assert exits == []
        await pilot.press("ctrl+c")
        await pilot.pause(0.2)
        assert exits == [True]

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("key", ["ctrl+q", "ctrl+c"])
def test_quit_asks_again_while_a_session_is_working(project, key):
    async def steps(pilot) -> None:
        app = pilot.app
        background = app.screen.conversation
        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.screen.conversation is not background)
        prompt = app.screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        background.post_message(messages.SessionUpdate(state="busy"))
        await wait_for(pilot, lambda: app.busy_session_count == 1)
        exits: list[bool] = []
        app.exit = lambda *args, **kwargs: exits.append(True)
        presses = 2 if key == "ctrl+c" else 1
        for _ in range(presses):
            await pilot.press(key)
            await pilot.pause(0.2)
        assert exits == []
        await pilot.press(key)
        await pilot.pause(0.3)
        assert exits == [True]

    drive(make_app(project, mode=None), steps)


# --- Keys that arrive ---------------------------------------------------------------


def test_no_default_key_is_one_a_terminal_cannot_send():
    from ui_support import collect_bindings

    unsafe = {
        (name, key)
        for name, bindings in collect_bindings().items()
        if name.startswith("toad.")
        for key, *_ in bindings
        if key in UNSAFE_KEYS
    }
    assert unsafe == set()


def test_sessions_screen_reaches_sessions_and_home(project):
    async def steps(pilot) -> None:
        app = pilot.app
        first = app.current_mode
        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.current_mode != first)
        second = app.current_mode
        await wait_for(
            pilot, lambda: app.screen.conversation.prompt.prompt_text_area.has_focus
        )
        await pilot.press("ctrl+s")
        await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
        await pilot.pause(0.2)
        await pilot.press("1")
        await wait_for(pilot, lambda: app.current_mode == first)
        await wait_for(pilot, lambda: isinstance(app.screen, MainScreen))
        await pilot.press("ctrl+s")
        await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
        await pilot.pause(0.2)
        await pilot.press("2")
        await wait_for(pilot, lambda: app.current_mode == second)
        # A digit with no session does nothing
        await pilot.press("ctrl+s")
        await wait_for(pilot, lambda: isinstance(app.screen, SessionsScreen))
        await pilot.pause(0.2)
        await pilot.press("9")
        await pilot.pause(0.2)
        assert isinstance(app.screen, SessionsScreen)
        await pilot.press("h")
        await wait_for(pilot, lambda: isinstance(app.screen, StoreScreen))

    drive(make_app(project, mode=None), steps)


# --- Found in review ----------------------------------------------------------------


def test_mistyped_toad_command_is_not_sent_to_the_agent(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        conversation.prompt.prompt_text_area.insert("/toad:typo")
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert agent.prompts == ["first"] and conversation.turn == "agent"
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")
        # With no turn either
        conversation.prompt.prompt_text_area.insert("/toad:typo")
        await pilot.press("enter")
        await pilot.pause(0.4)
        assert agent.prompts == ["first"] and not conversation._prompt_pending

    drive(make_app(project, mode=None), steps)


def test_startup_prompt_goes_through_the_guard(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        # The user was first
        assert conversation.accept_prompt("typed")
        conversation._initial_prompt = "from the command line"
        conversation.agent_ready = False
        conversation.agent_ready = True
        await wait_for(pilot, lambda: conversation._initial_prompt is None)
        await pilot.pause(0.3)
        assert agent.prompts == []
        assert conversation.prompt.text == "from the command line"

    drive(make_app(project, mode=None), steps)


def test_guard_is_released_when_the_send_is_cancelled(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        for worker in conversation.workers:
            if worker.name == "send_prompt_to_agent":
                worker.cancel()
        await wait_for(pilot, lambda: conversation.turn == "client")
        assert not conversation._prompt_pending
        await type_text(pilot, "second")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first", "second"])
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_ctrl_c_keeps_a_shell_draft_out_of_the_prompt_history(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        prompt = conversation.prompt
        await type_text(pilot, "!ls secret")
        await pilot.press("ctrl+c")
        await wait_for(pilot, lambda: prompt.text == "")
        assert prompt.shell_mode
        assert conversation.prompt_history.size == 0
        await pilot.press("up")
        await wait_for(pilot, lambda: prompt.text == "ls secret")
        assert prompt.shell_mode and agent.prompts == []

    drive(make_app(project, mode=None), steps)


def test_ctrl_c_leaves_a_selection_in_the_conversation_to_be_copied(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        await type_text(pilot, "go")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["go"])
        await type_text(pilot, "draft")
        screen = pilot.app.screen
        screen.get_selected_text = lambda: "selected output"
        await pilot.press("ctrl+c")
        await pilot.pause(0.3)
        assert agent.cancels == 0 and conversation.prompt.text == "draft"
        del screen.get_selected_text
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_quit_question_has_its_own_five_seconds(project, monkeypatch):
    """Three presses quit, however the first two are spaced."""
    import toad.app

    now = [1000.0]
    monkeypatch.setattr(toad.app, "monotonic", lambda: now[0])

    async def steps(pilot) -> None:
        app = pilot.app
        conversation, agent = await with_agent(pilot)
        conversation.post_message(messages.SessionUpdate(state="busy"))
        await wait_for(pilot, lambda: app.busy_session_count == 1)
        exits: list[bool] = []
        app.exit = lambda *args, **kwargs: exits.append(True)
        app.action_help_quit()
        now[0] += 4.0
        app.action_help_quit()
        assert exits == []
        now[0] += 2.0
        app.action_help_quit()
        assert exits == [True]

    drive(make_app(project, mode=None), steps)


def test_blank_startup_prompt_does_not_hold_the_guard(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        conversation._initial_prompt = "   "
        conversation.agent_ready = False
        conversation.agent_ready = True
        await wait_for(pilot, lambda: conversation._initial_prompt is None)
        await pilot.pause(0.3)
        assert not conversation._prompt_pending
        await type_text(pilot, "real")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["real"])
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)


def test_guard_is_held_until_the_turn_is_cleaned_up(project):
    """A prompt sent as the turn ends is refused, or sent once. Never dropped."""

    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        text_area = conversation.prompt.prompt_text_area
        await type_text(pilot, "first")
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first"])
        released: list[bool] = []
        turn_over = conversation.agent_turn_over

        async def record(stop_reason) -> None:
            # Enter arrives after the agent answered and before the cleanup
            text_area.insert("second")
            text_area.action_submit()
            released.append(conversation._prompt_pending)
            await turn_over(stop_reason)

        conversation.agent_turn_over = record
        agent.finish.set()
        await wait_for(pilot, lambda: released)
        await wait_for(pilot, lambda: conversation.turn == "client")
        await pilot.pause(0.3)
        # Refused, with the draft kept
        assert released == [True]
        assert agent.prompts == ["first"] and conversation.prompt.text == "second"
        del conversation.agent_turn_over
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.prompts == ["first", "second"])
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.turn == "client")

    drive(make_app(project, mode=None), steps)
