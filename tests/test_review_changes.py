"""The row of the changes of a turn, and the screen to review them."""

from __future__ import annotations

from toad.acp import messages as acp_messages
from toad.screens.permissions import ReviewScreen
from toad.turn_changes import TurnChanges
from toad.widgets.changes_row import ChangesRow

from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_prompt_keys import type_text, with_agent
from ui_support import make_app, wait_for


def edit(number: int, status: str, *diffs: tuple[str, str | None, str]):
    content = [
        {"type": "diff", "path": path, "oldText": old, "newText": new}
        for path, old, new in diffs
    ]
    call = {
        "sessionUpdate": "tool_call",
        "toolCallId": f"edit-{number}",
        "title": "Edit",
        "kind": "edit",
        "status": status,
        "content": content,
    }
    return acp_messages.ToolCall(call)


def test_changes_from_first_text_to_last():
    changes = TurnChanges()
    for call in (
        edit(1, "completed", ("a.py", "1\n2\n", "1\nx\n"), ("b.py", None, "new\n")),
        edit(2, "completed", ("a.py", "1\nx\n", "1\ny\nz\n")),
    ):
        changes.add(call.tool_call)
    assert {path: (c.before, c.after) for path, c in changes.files.items()} == {
        "a.py": ("1\n2\n", "1\ny\nz\n"),
        "b.py": (None, "new\n"),
    }
    assert changes.counts == (3, 1)


async def turn(pilot, *calls) -> tuple:
    conversation, agent = await with_agent(pilot)
    await type_text(pilot, "go")
    await pilot.press("enter")
    await wait_for(pilot, lambda: conversation.turn == "agent")
    for call in calls:
        await conversation.on_acp_tool_call_update(call)
    agent.finish.set()
    await wait_for(pilot, lambda: conversation.turn == "client")
    await pilot.pause(0.2)
    return conversation, agent


def test_row_counts_completed_edits(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(
            pilot,
            edit(1, "completed", ("a.py", "a\n", "b\n")),
            edit(2, "pending", ("a.py", "b\n", "c\n")),
            # Denied or failed edits are left out
            edit(3, "failed", ("c.py", "", "c\n")),
            edit(4, "completed", ("b.py", None, "1\n2\n")),
            # A call that is complete is counted once
            edit(1, "completed", ("a.py", "a\n", "b\n")),
        )
        (row,) = conversation.query(ChangesRow)
        assert "Changed 2 files +3 −1" in screen_text(pilot.app)
        assert list(row.changes.files) == ["a.py", "b.py"]

    drive(make_app(project, mode=None), steps)


def test_turn_with_no_edits_has_no_row(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot)
        assert not conversation.query(ChangesRow)
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: "No changes to review" in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps)


def test_review_opens_from_the_row_and_the_key(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(
            pilot,
            edit(1, "completed", ("src/a.py", "one\n", "two\n"), ("b.py", None, "b\n")),
        )
        row = conversation.query_one(ChangesRow)
        for opener in ("click", "ctrl+t"):
            if opener == "click":
                await pilot.click(row)
            else:
                await pilot.press("ctrl+t")
            await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
            screen = pilot.app.screen
            await wait_for(pilot, lambda: screen.navigator.option_count == 2)
            text = screen_text(pilot.app)
            assert "src/a.py" in text and "two" in text
            await pilot.press("escape")
            await wait_for(pilot, lambda: not isinstance(pilot.app.screen, ReviewScreen))

    drive(make_app(project, mode=None), steps)


def test_review_command(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot, edit(1, "completed", ("a.py", "", "x\n")))
        await type_text(pilot, "/toad:review")
        # The first takes the completion
        await pilot.press("enter")
        await pilot.press("enter")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        screen = pilot.app.screen
        await wait_for(pilot, lambda: screen.navigator.option_count == 1)

    drive(make_app(project, mode=None), steps)
