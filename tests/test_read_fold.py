"""Reads in a row are folded into one row."""

from __future__ import annotations

import pytest

from toad.acp import messages as acp_messages
from toad.widgets.agent_response import AgentResponse
from toad.widgets.read_fold import ReadFold
from toad.widgets.tool_call import ToolCall

from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_conversation import lines
from ui_support import make_app, wait_for


def read(number: int, status: str = "completed", kind: str = "read"):
    return acp_messages.ToolCall(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": f"read-{number}",
            "title": f"Read file{number}.py",
            "kind": kind,
            "status": status,
        }
    )


def update(number: int, **fields):
    call = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": f"read-{number}",
        "title": f"Read file{number}.py",
        "kind": "read",
        **fields,
    }
    return acp_messages.ToolCallUpdate(call, call)


async def post(pilot, *messages) -> None:
    conversation = pilot.app.screen.conversation
    for message in messages:
        await conversation.on_acp_tool_call_update(message)
    await pilot.pause(0.2)


def rows(pilot) -> list[str]:
    conversation = pilot.app.screen.conversation
    return [
        lines(child)[0].strip()
        for child in conversation.contents.displayed_children
        if child.region
    ]


def test_fold_has_the_left_edge_of_a_tool_call(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1, kind="edit"), read(2), read(3), read(4))
        call, fold = conversation.contents.displayed_children

        def column(widget) -> int:
            line = lines(widget)[0]
            return widget.region.x + len(line) - len(line.lstrip())

        assert column(fold) == column(call)

    drive(make_app(project, mode=None), steps)


def test_two_reads_are_not_folded(project):
    async def steps(pilot) -> None:
        await post(pilot, read(1), read(2))
        assert not pilot.app.screen.query(ReadFold)

    drive(make_app(project, mode=None), steps)


def test_reads_in_a_row_are_one_row(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1, kind="edit"), read(2), read(3), read(4, "in_progress"))
        (fold,) = conversation.query(ReadFold)
        shown = rows(pilot)
        assert "file1" in shown[0]
        assert shown[1].startswith("▸ Read 3 files") and shown[1].endswith("●")
        assert len(shown) == 2
        # The next read is in the fold, and so is the update of one in it
        await post(pilot, read(5), update(4, status="completed"))
        assert rows(pilot)[1].startswith("▸ Read 4 files")
        assert rows(pilot)[1].endswith("✓")
        # Something else ends the row of reads
        await conversation.post(AgentResponse("Done"))
        await post(pilot, read(6), read(7))
        assert len(conversation.query(ReadFold)) == 1
        assert sum("file" in row for row in rows(pilot)[-2:]) == 2

    drive(make_app(project, mode=None), steps)


def test_fold_expands(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1), read(2), read(3))
        fold = conversation.query_one(ReadFold)
        await pilot.click(fold)
        await wait_for(pilot, lambda: len(rows(pilot)) == 4)
        assert rows(pilot)[0].startswith("▾ Read 3 files")
        await pilot.pause(0.3)
        await pilot.click(fold)
        await wait_for(pilot, lambda: len(rows(pilot)) == 1)
        # With the keyboard
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is fold)
        await pilot.press("space")
        await wait_for(pilot, lambda: len(rows(pilot)) == 4)
        await pilot.press("space")
        await wait_for(pilot, lambda: len(rows(pilot)) == 1)

    drive(make_app(project, mode=None), steps)


def test_failed_read_is_shown(project):
    async def steps(pilot) -> None:
        await post(pilot, read(1), read(2), read(3, "failed"))
        shown = rows(pilot)
        assert shown[0].startswith("▸ Read 3 files, 1 failed")
        assert "file3" in shown[1] and len(shown) == 2

    drive(make_app(project, mode=None), steps)


def test_fold_at_the_end_of_the_turn(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1), read(2), read(3, "pending"))
        await conversation.agent_turn_over("end_turn")
        await pilot.pause(0.2)
        assert rows(pilot)[0].endswith("–")

    drive(make_app(project, mode=None), steps)


def test_cursor_stays_on_its_block(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1), read(2))
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is not None)
        await post(pilot, read(3))
        fold = conversation.query_one(ReadFold)
        await wait_for(pilot, lambda: conversation.cursor_block is fold)

    drive(make_app(project, mode=None), steps)


def test_removed_fold_shows_its_reads(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await post(pilot, read(1), read(2), read(3))
        await conversation.query_one(ReadFold).remove()
        await pilot.pause(0.2)
        assert all(call.display for call in conversation.query(ToolCall))

    drive(make_app(project, mode=None), steps)
