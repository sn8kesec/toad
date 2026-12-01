"""Rows of tool calls: titles, numbers, output of commands, and expanded edits."""

from __future__ import annotations

import pytest

from toad import tool_rows
from toad.agent import AgentReady
from toad.tool_rows import diff_counts, format_duration, output_lines, relative_title, tail
from toad.widgets import tool_call as tool_call_module
from toad.widgets.tool_call import ToolCall, ToolCallHeader, ToolCallTail

from test_ui_contract import diff_content, drive, request, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_conversation import lines
from ui_support import make_app, wait_for


# --- Text -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Read /p/q/src/a.py", "Read src/a.py"),
        ("/p/q/a.py", "a.py"),
        ("Edit '/p/q/a b.py' (/p/q/c.py)", "Edit 'a b.py' (c.py)"),
        # Not a file in the project
        ("Read /p/qq/a.py", "Read /p/qq/a.py"),
        ("Read /x/p/q/a.py", "Read /x/p/q/a.py"),
        ("List /p/q/", "List /p/q/"),
        ("List /p/q", "List /p/q"),
    ],
)
def test_relative_title(title, expected):
    assert relative_title(title, "/p/q") == expected


def test_relative_title_in_the_root():
    assert relative_title("Read /a.py", "/") == "Read /a.py"


@pytest.mark.parametrize(
    "old, new, expected",
    [
        ("", "a\nb\n", (2, 0)),
        ("a\nb\n", "", (0, 2)),
        ("a\nb\nc\n", "a\nx\ny\nc\n", (2, 1)),
        ("a\n", "a\n", (0, 0)),
        ("a\n" + "\n" * 300, "b\n" + "\n" * 300, (1, 1)),
        ("a\n" * 2000, "", (0, 2000)),
        # It would take long
        ("x\n" + "a\n" * 2000 + "x\n", "y\n" + "a\n" * 2000 + "y\n", None),
        # Not this, as the lines are not repeated
        (
            "x\n" + "".join(f"{n}\n" for n in range(2000)) + "x\n",
            "y\n" + "".join(f"{n}\n" for n in range(2000)) + "y\n",
            (2, 2),
        ),
    ],
)
def test_diff_counts(old, new, expected):
    assert diff_counts(old, new) == expected


def test_output_lines():
    assert output_lines("```console\na\n\nb\n```") == ["a", "", "b"]
    assert output_lines("a\r\nb\n \n") == ["a", "b"]
    assert tail(output_lines("10%\r50%\r90%\r\n")) == ["90%"]
    assert output_lines("10%\r50%\r90%\r") == ["10%\r50%\r90%"]
    assert output_lines("\n") == output_lines("") == []


def test_tail():
    assert tail(["1", "2", "", "\x1b[31m3\x1b[0m", "4  "]) == ["2", "3", "4"]
    assert tail(["10%\r50%\r90%\r"]) == ["90%"]
    (line,) = tail(["\x1bc\x9b31m\x1b]0;title\x07\x1b[3"])
    assert line.isprintable()
    assert len(tail(["x" * 100_000])[0]) == tool_rows.MAX_TAIL_CHARACTERS


def test_format_duration():
    assert [format_duration(value) for value in (1.9, 65, 3600)] == [
        "1s",
        "1m 05s",
        "1h 00m 00s",
    ]


# --- Rows -------------------------------------------------------------------------


def text(value: str) -> dict:
    return {"type": "content", "content": {"type": "text", "text": value}}


def call(
    kind: str, status: str, title: str = "Title", content=(), id: str = "call-1"
) -> ToolCall:
    return ToolCall(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": id,
            "title": title,
            "kind": kind,
            "status": status,
            "content": list(content),
        },
        id=id,
    )


def test_title_is_one_line_relative_to_the_project(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        path = conversation.project_path
        read = await conversation.post(call("read", "completed", f"Read {path}/a.py"))
        await pilot.pause(0.1)
        assert lines(read.query_one(ToolCallHeader))[0].startswith("▸ Read a.py")
        await read.remove()
        # A command is shown as it runs
        command = f"cat {path}/a.py\nls"
        run = await conversation.post(call("execute", "completed", command, [text("x")]))
        await pilot.pause(0.1)
        assert run._row_title == command.replace("\n", " ")
        assert len(lines(run.query_one(ToolCallHeader))) == 1
        run.expanded = True
        assert run._row_title == command
        run.tool_call = {**run.tool_call, "title": "one\x1bc\ntwo"}
        assert run._row_title == "one c\ntwo"

    drive(make_app(project, mode=None), steps)


def test_edit_shows_counts_and_is_expanded(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        edit = await conversation.post(
            call("edit", "pending", "Edit", diff_content() * 2)
        )
        await pilot.pause(0.2)
        added, removed = diff_counts(*next(iter(edit._diffs)))
        assert edit.expanded
        row = lines(edit.query_one(ToolCallHeader))[0]
        assert row.rstrip().endswith(f"+{added * 2} −{removed * 2} ○")
        # What the user closed stays closed
        edit.expanded = False
        await edit.update_tool_call({**edit.tool_call, "status": "completed"})
        assert not edit.expanded
        await pilot.resize_terminal(30, 24)
        await pilot.pause(0.2)
        assert f"+{added * 2}" not in lines(edit.query_one(ToolCallHeader))[0]

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize(
    "setting, kind, status, expected",
    [
        ("edits", "edit", "failed", True),
        ("edits", "execute", "failed", True),
        ("edits", "execute", "completed", False),
        ("never", "edit", "completed", False),
        ("fail", "edit", "completed", False),
    ],
)
def test_expand_setting(project, setting, kind, status, expected):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        content = diff_content() if kind == "edit" else [text("out")]
        posted = await conversation.post(call(kind, status, content=content))
        await pilot.pause(0.1)
        assert posted.expanded is expected

    drive(make_app(project, mode=None, tools={"expand": setting}), steps)


def test_command_shows_its_last_lines_and_time(project, monkeypatch):
    clock = 100.0
    monkeypatch.setattr(tool_call_module, "monotonic", lambda: clock)

    async def steps(pilot) -> None:
        nonlocal clock
        conversation = pilot.app.screen.conversation
        run = await conversation.post(call("execute", "in_progress", "make"))
        await pilot.pause(0.1)
        assert not run.query_one(ToolCallTail).display
        output = [text("\n".join(f"[b]line {number}" for number in range(1, 6)))]
        await run.update_tool_call({**run.tool_call, "content": output})
        await pilot.pause(0.1)
        shown = [line.strip() for line in lines(run.query_one(ToolCallTail))]
        assert shown == ["[b]line 3", "[b]line 4", "[b]line 5"]
        clock += 65
        await wait_for(
            pilot, lambda: "1m 05s ●" in lines(run.query_one(ToolCallHeader))[0]
        )
        # All of the output is shown instead
        run.expanded = True
        await pilot.pause(0.1)
        assert not run.query_one(ToolCallTail).display
        run.expanded = False
        await run.update_tool_call({**run.tool_call, "status": "completed"})
        clock += 60
        await pilot.pause(0.1)
        assert "1m 05s +5 lines ✓" in lines(run.query_one(ToolCallHeader))[0]
        assert not run.query_one(ToolCallTail).display

    drive(make_app(project, mode=None), steps)


def test_calls_from_an_earlier_session_have_no_time(project, monkeypatch):
    clock = 100.0
    monkeypatch.setattr(tool_call_module, "monotonic", lambda: clock)

    async def steps(pilot) -> None:
        nonlocal clock
        conversation = pilot.app.screen.conversation
        conversation.agent_ready = False
        done = await conversation.post(call("execute", "in_progress", "make"))
        left = call("execute", "in_progress", "left", [text("out")], "call-2")
        await conversation.post(left)
        clock += 60
        await done.update_tool_call(
            {**done.tool_call, "status": "completed", "content": [text("x")]}
        )
        conversation.post_message(AgentReady())
        await wait_for(pilot, lambda: conversation.agent_ready)
        clock += 60
        await pilot.pause(0.1)
        assert done._row_detail.plain == "+1 line"
        assert left._row_detail.plain == "+1 line"
        assert lines(left.query_one(ToolCallHeader))[0].rstrip().endswith("–")
        assert not left.query_one(ToolCallTail).display

    drive(make_app(project, mode=None), steps)


def test_time_is_kept_at_the_end_of_the_turn(project, monkeypatch):
    clock = 100.0
    monkeypatch.setattr(tool_call_module, "monotonic", lambda: clock)

    async def steps(pilot) -> None:
        nonlocal clock
        conversation = pilot.app.screen.conversation
        run = await conversation.post(call("execute", "in_progress", "make"))
        clock += 5
        await run.update_tool_call({**run.tool_call, "status": "pending"})
        clock += 60
        # The time goes on
        await run.update_tool_call({**run.tool_call, "status": "in_progress"})
        clock += 2
        await run.update_tool_call({**run.tool_call, "status": "completed"})
        await conversation.agent_turn_over("end_turn")
        await pilot.pause(0.1)
        assert run._row_detail.plain == "7s"

    drive(make_app(project, mode=None), steps)


def test_status_update_keeps_the_diff(project):
    from textual_diff_view import DiffView

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        edit = await conversation.post(call("edit", "pending", "E " * 90, diff_content()))
        await wait_for(pilot, lambda: len(edit.query(DiffView)) == 1)
        # A row that Toad expanded keeps to a line
        header = edit.query_one(ToolCallHeader)
        await wait_for(pilot, lambda: header.size.height == 1)
        diff = edit.query_one(DiffView)
        await edit.update_tool_call(
            {**edit.tool_call, "status": "failed", "content": diff_content()}
        )
        await pilot.pause(0.1)
        assert edit.query_one(DiffView) is diff and edit.has_class("-failed")
        assert "failed" in edit.query_one(ToolCallHeader).visual.plain
        await edit.update_tool_call({**edit.tool_call, "content": diff_content() * 2})
        await wait_for(pilot, lambda: len(edit.query(DiffView)) == 2)
        edit.expanded = False
        edit.expanded = True
        await wait_for(pilot, lambda: edit.query_one(ToolCallHeader).size.height > 1)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("status, mark", [("pending", "–"), ("in_progress", "–"), (None, "–"), ("failed", "failed")])
def test_call_with_no_result_at_the_end_of_the_turn(project, status, mark):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        run = await conversation.post(call("execute", status, "make", [text("out")]))
        await pilot.pause(0.1)
        await conversation.agent_turn_over("end_turn")
        await pilot.pause(0.1)
        assert lines(run.query_one(ToolCallHeader))[0].rstrip().endswith(mark)
        assert not run.query_one(ToolCallTail).display

    drive(make_app(project, mode=None), steps)


def test_large_edit_leaves_the_prompt_and_the_approval(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        diff = {
            "type": "diff",
            "path": "big.py",
            "oldText": "",
            "newText": "".join(f"line {number}\n" for number in range(500)),
        }
        await conversation.post(call("edit", "pending", "Edit big.py", [diff]))
        request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for(pilot, lambda: "wishes to change 1 file" in screen_text(pilot.app))
        prompt = conversation.prompt.prompt_text_area
        assert prompt.region and pilot.app.screen.region.contains_region(prompt.region)

    drive(make_app(project, mode=None), steps, (80, 24))


def test_selection_is_copied_with_a_flash(project):
    async def steps(pilot) -> None:
        app = pilot.app
        copied: list[str] = []
        notices: list[str] = []
        app.copy_to_clipboard = copied.append
        app.notify = lambda message, **kwargs: notices.append(message)
        app.screen.get_selected_text = lambda: "some text"
        await app.on_text_selected()
        await wait_for(pilot, lambda: "Copied selection" in screen_text(app))
        assert copied == ["some text"] and notices == []

    drive(make_app(project, mode=None), steps)
