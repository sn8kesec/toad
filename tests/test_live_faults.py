"""Faults found by running Toad by hand with live agents."""

from __future__ import annotations

import asyncio
import shutil

import pytest

from toad.acp import messages as acp_messages
from toad.widgets.project_directory_tree import ProjectDirectoryTree

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import TEXT_CONTENT, diff_content, drive, request, screen_text
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for


# --- Approval card ----------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (80, 24)])
def test_edit_card_shows_the_file_and_the_draft(project, size):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        await pilot.press(*"mydraft")
        request(conversation, diff_content(), "edit")
        await wait_for(pilot, lambda: conversation.prompt.request is not None)
        await wait_for(pilot, lambda: "src/upload.py" in screen_text(pilot.app))
        text = screen_text(pilot.app)
        assert "wishes to change 1 file" in text
        assert "shift+tab" in text
        assert "mydraft" in text
        prompt = conversation.prompt.prompt_text_area
        assert pilot.app.screen.region.contains_region(prompt.region)
        conversation.prompt.cancel_requests()
        # The same card shows the options of the next request
        request(conversation, TEXT_CONTENT, "execute")
        await wait_for(pilot, lambda: "Always reject" in screen_text(pilot.app))

    drive(make_app(project, mode=None), steps, size)


# --- Tool results -----------------------------------------------------------------


@pytest.mark.parametrize("raw", [{"a": 1}, "text", ["a"], 1, None])
def test_tool_output_may_be_any_json(tmp_path, raw):
    async def run() -> list:
        target = Target()
        posted: list = []
        target.post_message = lambda message: posted.append(message) or True
        agent = make_agent(tmp_path, target)
        call = {"toolCallId": "call", "title": "Run"}
        for update in (
            {"sessionUpdate": "tool_call", "rawInput": raw, "status": "pending"},
            {
                "sessionUpdate": "tool_call_update",
                "status": "completed",
                "rawOutput": raw,
            },
        ):
            response = await agent.server.call(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"sessionId": "s", "update": {**call, **update}},
                }
            )
            assert response is None
        return posted

    posted = asyncio.run(run())
    assert isinstance(posted[0], acp_messages.ToolCall)
    assert posted[1].tool_call["status"] == "completed"


# --- A project that goes away -----------------------------------------------------


def test_a_removed_project_types_nothing(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        tree = pilot.app.screen.query_one(ProjectDirectoryTree)
        await wait_for(pilot, lambda: bool(tree.root.children))
        source = next(node for node in tree.root.children if "src" in str(node.label))
        source.expand()
        await wait_for(pilot, lambda: bool(source.children))
        # A directory in the project, then the project
        shutil.move(project / "src", project.parent / "src")
        await tree.reload()
        await pilot.pause(0.3)
        assert prompt.text == ""
        shutil.move(project, project.parent / "away")
        for _ in range(2):
            await tree.reload()
            await pilot.pause(0.3)
        assert prompt.text == ""
        # The tree fills again when the project is back, and a file can be inserted
        shutil.move(project.parent / "away", project)
        (project / "back.py").write_text("")
        await tree.reload()
        await wait_for(pilot, lambda: bool(tree.root.children))
        tree.focus()
        await wait_for(pilot, lambda: tree.has_focus)
        tree.move_cursor(tree.root.children[0])
        await pilot.press("enter")
        await wait_for(pilot, lambda: "back.py" in prompt.text)
        # A directory that is gone is not inserted when it is selected
        (project / "later").mkdir()
        await tree.reload()
        await wait_for(pilot, lambda: "later" in str(tree.root.children[0].label))
        (project / "later").rmdir()
        tree.move_cursor(tree.root.children[0])
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert "later" not in prompt.text

    drive(make_app(project, mode=None), steps)
