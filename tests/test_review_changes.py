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


def changes_of(*calls) -> TurnChanges:
    changes = TurnChanges()
    for call in calls:
        changes.add(call.tool_call["toolCallId"], call.tool_call)
    return changes


def files(changes: TurnChanges) -> list[tuple[str, str | None, str]]:
    return [(change.path, change.before, change.after) for change in changes.files]


def test_changes_from_first_text_to_last():
    changes = changes_of(
        edit(1, "completed", ("a.py", "1\n2\n", "1\nx\n"), ("b.py", None, "new\n")),
        edit(2, "completed", ("a.py", "1\nx\n", "1\ny\nz\n")),
    )
    assert files(changes) == [("a.py", "1\n2\n", "1\ny\nz\n"), ("b.py", None, "new\n")]
    assert changes.counts == (3, 1)


def test_order_is_the_order_the_calls_began():
    changes = TurnChanges()
    changes.begin("edit-1")
    changes.begin("edit-2")
    for call in (
        edit(2, "completed", ("a.py", "b\n", "c\n")),
        edit(1, "completed", ("a.py", "a\n", "b\n")),
    ):
        changes.add(call.tool_call["toolCallId"], call.tool_call)
    assert files(changes) == [("a.py", "a\n", "c\n")]


def test_parts_of_a_file_are_changes_of_their_own():
    changes = changes_of(
        edit(1, "completed", ("a.py", "one", "two")),
        edit(2, "completed", ("a.py", "three", "four")),
    )
    assert files(changes) == [("a.py", "one", "two"), ("a.py", "three", "four")]


def test_file_put_back_is_not_a_change():
    changes = changes_of(
        edit(1, "completed", ("a.py", "a\n", "b\n")),
        edit(2, "completed", ("a.py", "b\n", "a\n")),
    )
    assert files(changes) == []


def test_new_empty_file_is_a_change():
    changes = changes_of(edit(1, "completed", ("a.py", None, "")))
    assert files(changes) == [("a.py", None, "")]


def test_parts_of_one_file_are_one_file():
    changes = changes_of(
        edit(1, "completed", ("a.py", "one", "two")),
        edit(2, "completed", ("a.py", "three", "four")),
    )
    assert changes.file_count == 1


def test_later_diff_of_a_call_replaces_its_first():
    changes = changes_of(edit(1, "completed"))
    assert files(changes) == []
    changes.add("edit-1", edit(1, "completed", ("a.py", "", "x\n")).tool_call)
    assert files(changes) == [("a.py", "", "x\n")]


def files_listed(screen) -> int:
    """Files in the list of the review, which has headings as well."""
    return sum(1 for option in screen.navigator.options if option.id)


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
        assert [change.path for change in row.changes.files] == ["a.py", "b.py"]

    drive(make_app(project, mode=None), steps)


def test_diff_after_completion_on_the_wire(project, tmp_path):
    """The agent merges updates, so a diff may come after the status."""
    from test_ui_approval_safety import make_agent

    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        acp = make_agent(tmp_path, conversation)
        await type_text(pilot, "go")
        await pilot.press("enter")
        await wait_for(pilot, lambda: conversation.turn == "agent")
        base = {"toolCallId": "edit-1", "kind": "edit"}
        diff = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "b\n"}
        for update in (
            {"sessionUpdate": "tool_call", "title": "Edit", "status": "in_progress", **base},
            {"sessionUpdate": "tool_call_update", "status": "completed", **base},
            {"sessionUpdate": "tool_call_update", "content": [diff], **base},
        ):
            acp.rpc_session_update("s", update)
        await pilot.pause(0.3)
        agent.finish.set()
        await wait_for(pilot, lambda: conversation.query(ChangesRow))
        assert "Changed 1 file +1 −1" in screen_text(pilot.app)

    drive(make_app(project, mode=None), steps)


def test_clear_forgets_the_changes(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot, edit(1, "completed", ("a.py", "", "x\n")))
        await type_text(pilot, "/toad:clear")
        await pilot.press("enter")
        await pilot.press("enter")
        await wait_for(pilot, lambda: not conversation.query(ChangesRow))
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        await wait_for(pilot, lambda: "No changes" in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps)


def test_partial_clear_that_removes_the_row(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot, edit(1, "completed", ("a.py", "", "x\n")))
        row = conversation.query_one(ChangesRow)
        await row.remove()
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        await wait_for(pilot, lambda: "No changes" in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps)


def test_turn_with_no_edits_has_no_row(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot)
        assert not conversation.query(ChangesRow)
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        await wait_for(pilot, lambda: "No changes" in screen_text(pilot.app))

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
            await wait_for(pilot, lambda: files_listed(screen) >= 2)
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
        await wait_for(pilot, lambda: files_listed(screen) >= 1)

    drive(make_app(project, mode=None), steps)
