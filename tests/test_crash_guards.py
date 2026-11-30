"""Focused tests for crash guards and malformed external input handling."""

from __future__ import annotations

import asyncio

from toad.acp import messages as acp_messages
from toad.agent import AgentFail
from toad.history import History
from toad.widgets.note import Note
from toad.widgets.plan import Plan

from test_ui_contract import drive
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for


def test_guarded_handler_posts_note_once_and_fails_future(project, monkeypatch):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)

        def boom(_terminal_id: str):
            raise RuntimeError("broken terminal lookup")

        monkeypatch.setattr(conversation, "get_terminal", boom)
        loop = asyncio.get_running_loop()

        first = loop.create_future()
        second = loop.create_future()
        conversation.post_message(acp_messages.GetTerminalState("term-1", first))
        conversation.post_message(acp_messages.GetTerminalState("term-2", second))

        await wait_for(pilot, lambda: first.done() and second.done())
        await pilot.pause(0.1)

        assert isinstance(first.exception(), RuntimeError)
        assert isinstance(second.exception(), RuntimeError)
        error_notes = [
            note
            for note in conversation.query(Note)
            if "on_acp_get_terminal_state" in str(note.render())
        ]
        assert len(error_notes) == 1

    app = make_app(project, mode=None)
    drive(app, steps)


def test_malformed_plan_and_commands_are_skipped(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)

        # Non-iterable entries must not crash Conversation or MainScreen.
        conversation.post_message(acp_messages.Plan(None))
        await pilot.pause(0.1)
        assert pilot.app.screen.query_one("SideBar Plan", Plan).entries == []
        assert list(conversation.contents.query(Plan)) == []

        conversation.post_message(
            acp_messages.Plan(
                [
                    "not-a-dict",
                    {"priority": ["unhashable"], "status": {"bad": 1}},
                    {"content": "Do the thing", "priority": "low", "status": "completed"},
                ]
            )
        )
        conversation.post_message(
            acp_messages.AvailableCommandsUpdate(
                [
                    "not-a-dict",
                    {"description": "missing name"},
                    {"name": "", "description": "empty name"},
                    {"name": "ok", "description": None, "input": "not-a-dict"},
                ]
            )
        )
        await wait_for(
            pilot,
            lambda: any(
                cmd.command == "/ok" for cmd in conversation.prompt.slash_commands
            ),
        )
        await pilot.pause(0.2)

        sidebar_plan = pilot.app.screen.query_one("SideBar Plan", Plan)
        assert [str(entry.content) for entry in sidebar_plan.entries] == [
            "",
            "Do the thing",
        ]
        assert sidebar_plan.entries[0].priority == "medium"
        assert sidebar_plan.entries[0].status == "pending"
        conversation_plan = conversation.contents.query_one(Plan)
        assert [str(entry.content) for entry in conversation_plan.entries] == [
            "",
            "Do the thing",
        ]
        ok_cmd = next(
            cmd for cmd in conversation.prompt.slash_commands if cmd.command == "/ok"
        )
        assert ok_cmd.help == ""
        assert ok_cmd.hint is None

    app = make_app(project, mode=None)
    drive(app, steps)


def test_malformed_plan_preserves_active_plan_and_empty_list_clears(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)

        sidebar_plan = pilot.app.screen.query_one("SideBar Plan", Plan)

        # 1. Establish a valid active plan in both SideBar and Conversation.
        conversation.post_message(
            acp_messages.Plan(
                [
                    {"content": "Step 1", "priority": "high", "status": "in_progress"},
                    {"content": "Step 2", "priority": "low", "status": "completed"},
                ]
            )
        )
        await wait_for(
            pilot,
            lambda: (
                sidebar_plan.entries is not None
                and len(sidebar_plan.entries) == 2
                and len(conversation.contents.query(Plan)) == 1
                and conversation.contents.query_one(Plan).entries is not None
                and len(conversation.contents.query_one(Plan).entries) == 2
            ),
        )
        conversation_plan = conversation.contents.query_one(Plan)
        assert sidebar_plan.visible
        assert not sidebar_plan.query(".-no-plan")
        assert not conversation_plan.query(".-no-plan")

        # 2. Adjacent Plan (children[-1]): malformed payloads keep active plans.
        for bad_entries in (None, {"content": "bad"}, "not-a-list", 123):
            conversation.post_message(acp_messages.Plan(bad_entries))
        await pilot.pause(0.1)

        assert sidebar_plan.entries is not None
        assert [str(entry.content) for entry in sidebar_plan.entries] == [
            "Step 1",
            "Step 2",
        ]
        assert len(conversation.contents.query(Plan)) == 1
        assert conversation_plan.entries is not None
        assert [str(entry.content) for entry in conversation_plan.entries] == [
            "Step 1",
            "Step 2",
        ]
        assert not sidebar_plan.query(".-no-plan")
        assert not conversation_plan.query(".-no-plan")
        assert not conversation.query("Note.-error")

        # 3. Explicit empty list updates/clears both views legitimately.
        conversation.post_message(acp_messages.Plan([]))
        await wait_for(
            pilot,
            lambda: sidebar_plan.entries == [] and conversation_plan.entries == [],
        )
        await pilot.pause(0.1)

        assert len(conversation.contents.query(Plan)) == 1
        assert len(sidebar_plan.query(".-no-plan")) == 1
        assert len(conversation_plan.query(".-no-plan")) == 1

        # 4. Non-adjacent Plan (another widget follows): malformed payloads
        # neither wipe SideBar/inline Plan nor append a spurious Plan([]).
        conversation.post_message(
            acp_messages.Plan(
                [{"content": "Step 3", "priority": "medium", "status": "pending"}]
            )
        )
        await wait_for(
            pilot,
            lambda: (
                sidebar_plan.entries is not None
                and [str(entry.content) for entry in sidebar_plan.entries] == ["Step 3"]
                and conversation_plan.entries is not None
                and [str(entry.content) for entry in conversation_plan.entries]
                == ["Step 3"]
            ),
        )
        conversation.post_message(acp_messages.UserMessage("user", "Follow-up"))
        await wait_for(
            pilot,
            lambda: bool(conversation.contents.children)
            and not isinstance(conversation.contents.children[-1], Plan),
        )
        for bad_entries in (None, {"content": "bad"}, "not-a-list"):
            conversation.post_message(acp_messages.Plan(bad_entries))
        await pilot.pause(0.1)

        assert len(conversation.contents.query(Plan)) == 1
        assert sidebar_plan.entries is not None
        assert [str(entry.content) for entry in sidebar_plan.entries] == ["Step 3"]
        assert conversation_plan.entries is not None
        assert [str(entry.content) for entry in conversation_plan.entries] == ["Step 3"]
        assert not sidebar_plan.query(".-no-plan")
        assert not conversation_plan.query(".-no-plan")
        assert not conversation.query("Note.-error")

    app = make_app(project, mode=None)
    drive(app, steps)


def test_agent_fail_omits_message_and_details_from_telemetry(project, monkeypatch):
    events: list[tuple[str, dict]] = []

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)

        monkeypatch.setattr(
            pilot.app,
            "capture_event",
            lambda name, **kwargs: events.append((name, kwargs)),
        )
        conversation._agent_data = {"identity": "fake.test"}
        conversation.post_message(
            AgentFail("Error [/msg]", details="Trace [/details]", help="some-help")
        )
        await wait_for(
            pilot,
            lambda: any(
                "Error [/msg]" in str(note.render())
                and "Trace [/details]" in str(note.render())
                for note in conversation.query(Note)
            ),
        )
        assert events == [
            ("agent-session-error", {"agent": "fake.test", "help": "some-help"})
        ]

    app = make_app(project, mode=None)
    drive(app, steps)


def test_damaged_history_skips_bad_entries(tmp_path):
    history_path = tmp_path / "history.jsonl"
    history_path.write_text(
        "\n".join(
            [
                '{"input": "first"}',
                "{truncated",
                '"just a string"',
                '{"input": 123}',
                f'{{"input": {"9" * 4301}}}',
                '{"input": "second"}',
            ]
        )
        + "\n",
        "utf-8",
    )
    history = History(history_path)
    assert asyncio.run(history.open()) is True
    assert history.size == 2
    assert asyncio.run(history.get_entry(-2))["input"] == "first"
    assert asyncio.run(history.get_entry(-1))["input"] == "second"


def test_append_after_truncated_line_without_newline_survives_reopen(tmp_path):
    history_path = tmp_path / "history.jsonl"
    history_path.write_text('{"input": "first"}\n{"input": "cut', "utf-8")

    history = History(history_path)
    assert asyncio.run(history.open()) is True
    assert asyncio.run(history.append("after-crash")) is True

    reopened = History(history_path)
    assert asyncio.run(reopened.open()) is True
    assert reopened.size == 2
    assert asyncio.run(reopened.get_entry(-2))["input"] == "first"
    assert asyncio.run(reopened.get_entry(-1))["input"] == "after-crash"


def test_action_cancel_resets_flag_when_agent_cancel_raises(project):
    from textual.content import Content
    from toad.agent import AgentBase

    class FailingCancelAgent(AgentBase):
        async def cancel(self) -> bool:
            raise RuntimeError("cancel failed")

        async def stop(self) -> None:
            pass

        def get_info(self):
            return Content("agent")

    FailingCancelAgent.__abstractmethods__ = frozenset()

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)
        conversation.agent = FailingCancelAgent(project)

        worker = conversation.action_cancel()
        await worker.wait()
        assert conversation._cancelling is False

    app = make_app(project, mode=None)
    drive(app, steps)
