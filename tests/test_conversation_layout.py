"""The left edge of the conversation, the rail, and finished thoughts."""

from __future__ import annotations

import re

import pytest

from toad.widgets.agent_response import AgentResponse
from toad.widgets.agent_thought import AgentThought
from toad.widgets.conversation import Cursor
from toad.widgets.markdown_note import MarkdownNote
from toad.widgets.note import Note
from toad.widgets.shell_result import ShellResult
from toad.widgets.user_input import UserInput

from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_conversation import lines, tool_call
from ui_support import make_app, wait_for


def text_columns(widget) -> set[int]:
    """Columns where the text of lines on screen starts."""
    rows = (re.sub("[─-╿]", " ", line) for line in lines(widget))
    return {
        widget.region.x + len(row) - len(row.lstrip()) for row in rows if row.strip()
    }


def test_blocks_have_one_left_edge(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        columns = {}
        for widget in (
            UserInput("Hello"),
            AgentResponse("Hello"),
            AgentThought("Checking"),
            tool_call("completed"),
            ShellResult("ls"),
            Note("Note"),
            MarkdownNote("Note"),
            # Its border is at the first cell
            Note("Note", classes="-error"),
            MarkdownNote("Note", classes="-stop-reason"),
        ):
            block = await conversation.post(widget)
            await pilot.pause(0.2)
            assert (found := text_columns(block))
            columns[repr(widget)] = found
        assert len(set().union(*columns.values())) == 1, columns

    drive(make_app(project, mode=None), steps)


def rail(conversation) -> list[int]:
    """Rows on screen where the rail is drawn."""
    container = conversation.query_one("#cursor-container")
    x = container.region.x
    rows = conversation.app.screen._compositor.render_strips()
    top, bottom = conversation.window.region.y, conversation.window.region.bottom
    return [
        y
        for y in range(top, bottom)
        if "".join(segment.text for segment in rows[y].crop(x, x + 1)).strip()
    ]


def test_rail_is_beside_the_selected_block(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await conversation.post(UserInput("Hello"))
        await conversation.post(AgentResponse("one\n\ntwo\n\nthree"))
        await pilot.pause(0.2)
        assert rail(conversation) == []
        await pilot.press("alt+up")
        cursor = conversation.query_one(Cursor)
        await wait_for(pilot, lambda: cursor.follow_widget is not None)
        await pilot.pause(0.2)
        marked = rail(conversation)
        region = conversation.cursor_block_child.region
        assert marked and set(marked) <= set(range(region.y, region.bottom))

    drive(make_app(project, mode=None), steps)


THOUGHT = "\n\n**Reading [b]the\x1bc code**\n\nIt does this.\n\nAnd that."


def test_finished_thought_is_one_line(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post_agent_thought(THOUGHT)
        await wait_for(pilot, lambda: "And that." in screen_text(pilot.app))
        assert not thought.is_collapsed and not thought.can_expand()
        await conversation.post_agent_response("Done")
        # The agent has gone on
        conversation.new_block()
        await wait_for(pilot, lambda: thought.region.height == 1)
        assert lines(thought)[0].startswith(" ▸ Thought")
        assert lines(thought)[0].split() == ["▸", "Thought", *"Reading [b]the c code".split()]
        assert "And that." not in screen_text(pilot.app)
        for _ in range(2):
            await pilot.pause(0.3)
            await pilot.click(thought, offset=(3, 0))
            await wait_for(pilot, lambda: "And that." in screen_text(pilot.app))
            assert "▾ Thought" in screen_text(pilot.app)
            await pilot.pause(0.3)
            # A click on the text is not for the title
            await pilot.click(thought.children[-1], offset=(1, 0))
            await pilot.pause(0.3)
            assert thought.expanded
            await pilot.click(thought, offset=(3, 0))
            await wait_for(pilot, lambda: thought.region.height == 1)

    drive(make_app(project, mode=None), steps)


def test_finished_thought_expands_with_the_keyboard(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post_agent_thought(THOUGHT)
        await conversation.agent_turn_over("end_turn")
        await wait_for(pilot, lambda: thought.region.height == 1)
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is thought)
        await pilot.press("space")
        await wait_for(pilot, lambda: thought.region.height > 3)
        cursor = conversation.query_one(Cursor)
        await wait_for(pilot, lambda: cursor.region.height == thought.outer_size.height)
        await pilot.press("space")
        await wait_for(pilot, lambda: thought.region.height == 1)

    drive(make_app(project, mode=None), steps)


def test_next_thought_finishes_the_last(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        first = await conversation.post_agent_thought("first")
        conversation.new_block()
        second = await conversation.post_agent_thought("second")
        assert second is not first
        assert first.finished and not second.finished
        # More of the same thought
        assert await conversation.post_agent_thought(" more") is second
        assert not second.finished

    drive(make_app(project, mode=None), steps)


def test_finished_thought_is_shown_when_maximized(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post_agent_thought(THOUGHT)
        conversation.new_block()
        await wait_for(pilot, lambda: thought.region.height == 1)
        pilot.app.screen.maximize(thought)
        await wait_for(pilot, lambda: "And that." in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps)


def test_thought_stays_open_for_a_reader(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post_agent_thought(THOUGHT)
        await pilot.pause(0.2)
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is thought)
        # It can not be collapsed while the agent adds to it
        assert not conversation.check_action("collapse_block", ())
        assert not conversation.check_action("expand_block", ())
        marked, region = rail(conversation), thought.region
        conversation.new_block()
        await pilot.pause(0.5)
        assert thought.finished and not thought.is_collapsed
        assert (rail(conversation), thought.region) == (marked, region)
        await pilot.press("space")
        await wait_for(pilot, lambda: thought.region.height == 1)
        await wait_for(pilot, lambda: rail(conversation) == [thought.region.y])

    drive(make_app(project, mode=None), steps)


def test_full_title_of_a_tool_call_with_no_output(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        call = await conversation.post(tool_call("completed", "word " * 90))
        await pilot.pause(0.2)
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is call)
        await pilot.press("space")
        await wait_for(pilot, lambda: call.size.height > 2)

    drive(make_app(project, mode=None), steps)


def test_thought_above_the_selected_block_stays_open(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post_agent_thought(THOUGHT)
        note = Note("Note")
        # Without a new block, which would finish the thought
        await conversation.post(note, new_block=False)
        await pilot.pause(0.2)
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is note)
        await pilot.pause(0.2)
        before = note.region, rail(conversation)
        conversation.new_block()
        await pilot.pause(0.5)
        assert thought.finished
        assert (note.region, rail(conversation)) == before

    drive(make_app(project, mode=None), steps)


def test_summary_has_text_that_is_not_shown_yet(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        for fragment in ("**Rea", "ding", " it**\n\n", "More"):
            thought = await conversation.post_agent_thought(fragment)
        conversation.new_block()
        assert thought.summary == "Reading it"
        assert "Reading it" in str(thought.border_title)
        assert thought.get_block_content("clipboard") == "**Reading it**\n\nMore"

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize(
    "source, expected", [("", ""), ("---\n\n", ""), ("# Title\ntext", "Title")]
)
def test_summary(source, expected):
    assert AgentThought(source).summary == expected
