"""Layout of the conversation, sidebar, prompt, and tabs."""

from __future__ import annotations

from functools import partial

import pytest
from textual.color import Color
from textual.content import Content
from textual.geometry import Spacing
from textual.visual import RenderOptions
from textual.widgets import Collapsible, Footer, Static

from toad.acp import messages as acp_messages
from toad import messages
from toad.agent import AgentFail
from toad.session_tracker import SessionDetails
from toad.ui_tokens import TEXT_CONTRAST, contrast_ratio
from toad.widgets.agent_response import AgentResponse
from toad.widgets.agent_thought import AgentThought
from toad.widgets.note import Note
from toad.widgets.plan import Plan
from toad.widgets.project_directory_tree import ProjectDirectoryTree
from toad.widgets.question import Ask, Question
from toad.widgets.session_tabs import SessionsTabs
from toad.widgets.side_bar import SideBar
from toad.widgets.throbber import Throbber
from toad.widgets.tool_call import ToolCall, ToolCallHeader
from toad.widgets.user_input import UserInput

from test_ui_contract import SIZES, THEMES, TEXT_CONTENT, drive, request, screen_text
from test_ui_contract import focus_request
from test_ui_contract import project  # noqa: F401
from ui_support import PERMISSION_OPTIONS, make_app, wait_for

EMOJI = "🔧⌛👉📁📂📄🐸▌▐"


def tool_call(status: str, title: str = "Read src/main.py", content=(), call_id="call-1"):
    return ToolCall(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": title,
            "kind": "read",
            "status": status,
            "content": list(content),
        },
        id=call_id,
    )


def lines(widget) -> list[str]:
    """Text on screen in the region of a widget."""
    region = widget.region
    rows = widget.app.screen._compositor.render_strips()[region.y : region.bottom]
    return [
        "".join(segment.text for segment in row.crop(region.x, region.right))
        for row in rows
    ]


def flat_contrast(widget) -> float:
    _, _, background, color = widget.colors
    return contrast_ratio(background, background + color)


# --- Sidebar --------------------------------------------------------------------


@pytest.mark.parametrize("hide, width", [(False, 100), (False, 99), (True, 100), (True, 99)])
def test_sidebar_docks_from_100_columns(project, hide, width):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        side_bar = screen.query_one(SideBar)
        conversation = screen.conversation
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)
        await pilot.pause()
        if width >= 100 and not hide:
            assert side_bar.region.x == 0
            assert conversation.region.x == side_bar.region.right
        else:
            assert side_bar.region.right <= 0
            assert conversation.region.x == 0
            assert conversation.region.width == width

    app = make_app(project, mode=None, ui={"column": False}, sidebar={"hide": hide})
    drive(app, steps, (width, 30))


@pytest.mark.parametrize("hide, width", [(False, 80), (False, 99), (True, 140)])
def test_sidebar_overlay_covers_the_conversation(project, hide, width):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        side_bar = screen.query_one(SideBar)
        conversation = screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await conversation.post(AgentResponse("z" * 2000))
        await pilot.pause(0.2)
        assert "zzz" in screen_text(pilot.app)
        await pilot.press("ctrl+b")
        await wait_for(pilot, lambda: side_bar.region.x == 0)
        assert conversation.region.width == width
        # The sidebar is on top, and nothing shows through
        assert screen.get_widget_at(20, 20)[0] in side_bar.walk_children(with_self=True)
        assert side_bar.styles.background.a == 1
        assert side_bar.layer == "sidebar"
        assert screen.layers.index("sidebar") > screen.layers.index("screen")
        assert screen.layers.index("sidebar") > screen.layers.index("base")
        text = "\n".join(lines(side_bar))
        assert "Plan" in text and "Project" in text
        assert "z" not in text
        await pilot.press("escape")
        await wait_for(pilot, lambda: side_bar.region.right <= 0)
        assert prompt.prompt_text_area.has_focus

    app = make_app(project, mode=None, ui={"column": False}, sidebar={"hide": hide})
    drive(app, steps, (width, 30))


@pytest.mark.parametrize("start, end", [(100, 99), (99, 100)])
def test_resize_with_sidebar_focused(project, start, end):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        side_bar = screen.query_one(SideBar)
        conversation = screen.conversation
        prompt = conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await pilot.press("ctrl+b")
        await wait_for(pilot, lambda: side_bar.region.x == 0)
        await pilot.resize_terminal(end, 30)
        await pilot.pause(0.2)
        assert side_bar.has_focus_within
        assert side_bar.region.x == 0
        await pilot.press("escape")
        await wait_for(pilot, lambda: prompt.prompt_text_area.has_focus)
        await pilot.pause()
        if end == 100:
            assert side_bar.region.x == 0
            assert conversation.region.x == side_bar.region.right
        else:
            assert side_bar.region.right <= 0
            assert conversation.region.width == 99

    app = make_app(project, mode=None, ui={"column": False})
    drive(app, steps, (start, 30))


def test_sidebar_panels_are_collapsible(project):
    async def steps(pilot) -> None:
        side_bar = pilot.app.screen.query_one(SideBar)
        panels = list(side_bar.query(Collapsible))
        assert [panel.title for panel in panels] == ["Plan", "Project"]
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert "▾ Plan" in screen_text(pilot.app)
        await pilot.press("enter")
        await pilot.pause()
        assert panels[0].collapsed
        assert "▸ Plan" in screen_text(pilot.app)

    drive(make_app(project, mode=None), steps)


def test_plan_status_glyphs(project):
    async def steps(pilot) -> None:
        plan = pilot.app.screen.query_one("SideBar Plan", Plan)
        plan.entries = [
            Plan.Entry(Content("[b]First[/]"), "medium", "completed"),
            Plan.Entry(Content("Second"), "medium", "in_progress"),
            Plan.Entry(Content("Third"), "medium", "pending"),
        ]
        await pilot.pause(0.1)
        assert [line.strip() for line in lines(plan)] == [
            "✓ [b]First[/]",
            "● Second",
            "○ Third",
        ]

    drive(make_app(project, mode=None), steps)


def test_file_tree_glyphs(project):
    (project / "notes.md").write_text("x")

    async def steps(pilot) -> None:
        tree = pilot.app.screen.query_one("#project_directory_tree", ProjectDirectoryTree)
        await wait_for(pilot, lambda: len(tree.root.children) == 2)
        tree.root.children[0].expand()
        await wait_for(pilot, lambda: tree.root.children[0].children)
        await pilot.pause(0.2)
        rows = [line.rstrip() for line in lines(tree)[:4]]
        assert rows == [" ▾ project", "   ▾ src", "       main.py", "     notes.md"]

    drive(make_app(project, mode=None), steps)


# --- Conversation -----------------------------------------------------------------


@pytest.mark.parametrize(
    "status, mark",
    [("completed", "✓"), ("pending", "○"), ("in_progress", "●"), ("failed", "failed")],
)
@pytest.mark.parametrize("title", ["Read src/main.py", "Read " + "very_long_" * 40])
def test_tool_call_is_one_row_with_status_at_the_right(project, status, mark, title):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await conversation.post(tool_call(status, title))
        await pilot.pause(0.1)
        header = pilot.app.screen.query_one(ToolCallHeader)
        (row,) = lines(header)
        assert row.startswith("▸ Read ")
        assert row.rstrip().endswith(mark)
        assert len(row) - len(row.rstrip()) <= 1
        assert title in header.visual.plain

    drive(make_app(project, mode=None), steps, (80, 24))


def test_expanded_tool_call_shows_the_full_title(project):
    title = "Run " + "word " * 60
    output = {"type": "content", "content": {"type": "text", "text": "[b]boom"}}

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        call = await conversation.post(tool_call("failed", title, [output]))
        header = call.query_one(ToolCallHeader)
        call.expanded = True
        await pilot.pause(0.1)
        rows = lines(header)
        assert rows[0].startswith("▾ Run ")
        assert rows[0].rstrip().endswith("failed")
        assert " ".join(rows).count("word") == 60
        assert "[b]boom" in screen_text(pilot.app)
        await pilot.click(header)
        await pilot.pause(0.1)
        assert not call.expanded
        assert len(lines(header)) == 1

    drive(make_app(project, mode=None), steps)


def test_tool_call_expanded_by_setting_shows_it(project):
    output = {"type": "content", "content": {"type": "text", "text": "boom"}}

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        failed = tool_call("failed", "Run tests", [output])
        failed.tool_call["kind"] = "execute"
        updated = tool_call("pending", "Run tests", call_id="call-2")
        for call in (failed, updated):
            await conversation.post(call)
        await updated.update_tool_call(failed.tool_call)
        await pilot.pause(0.1)
        for call in (failed, updated):
            assert call.expanded
            assert lines(call.query_one(ToolCallHeader))[0].startswith("▾ ")

    drive(make_app(project, mode=None, tools={"expand": "fail"}), steps)


def test_tool_call_update_changes_status(project):
    async def steps(pilot) -> None:
        call = await pilot.app.screen.conversation.post(tool_call("pending"))
        for status, mark in (("in_progress", "●"), ("completed", "✓")):
            await call.update_tool_call({**call.tool_call, "status": status})
            await pilot.pause(0.1)
            assert lines(call.query_one(ToolCallHeader))[0].rstrip().endswith(mark)

    drive(make_app(project, mode=None), steps)


def test_tool_call_manual_collapse_survives_update(project):
    output = {"type": "content", "content": {"type": "text", "text": "output"}}

    async def steps(pilot) -> None:
        call = tool_call("in_progress", "Run tests", [output])
        call.tool_call["kind"] = "execute"
        await pilot.app.screen.conversation.post(call)
        await pilot.pause(0.1)
        assert call.expanded
        await pilot.click(call.query_one(ToolCallHeader))
        await pilot.pause(0.1)
        assert not call.expanded
        await call.update_tool_call({**call.tool_call, "status": "completed"})
        await pilot.pause(0.1)
        assert not call.expanded

    drive(make_app(project, mode=None, tools={"expand": "always"}), steps)


def test_tool_call_hidden_diff_lazy_mount_and_update(project):
    from textual_diff_view import DiffView

    diff1 = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "b\n"}
    diff2 = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "c\n"}
    diff3 = {"type": "diff", "path": "a.py", "oldText": "a\n", "newText": "updated_line\n"}

    async def steps(pilot) -> None:
        call = tool_call("in_progress", "Edit a.py", [diff1])
        call.tool_call["kind"] = "edit"
        await pilot.app.screen.conversation.post(call)
        await pilot.pause(0.1)
        assert not call.expanded
        assert not call.query(DiffView)

        await call.update_tool_call(
            {**call.tool_call, "status": "completed", "content": [diff2]}
        )
        await pilot.pause(0.1)
        assert not call.expanded
        assert not call.query(DiffView)

        await pilot.click(call.query_one(ToolCallHeader))
        await wait_for(pilot, lambda: bool(call.query(DiffView)))
        assert call.expanded

        await call.update_tool_call({**call.tool_call, "content": [diff3]})
        await pilot.pause(0.1)
        assert call.expanded
        assert len(call.query(DiffView)) == 1
        assert "updated_line" in screen_text(pilot.app)

    drive(make_app(project, mode=None, tools={"expand": "never"}), steps)


def test_tool_call_auto_expands_on_fail_when_not_manually_overridden(project):
    output = {"type": "content", "content": {"type": "text", "text": "boom"}}

    async def steps(pilot) -> None:
        call = tool_call("in_progress", "Run tests", [output])
        call.tool_call["kind"] = "execute"
        await pilot.app.screen.conversation.post(call)
        await pilot.pause(0.1)
        assert not call.expanded
        await call.update_tool_call({**call.tool_call, "status": "failed"})
        await pilot.pause(0.1)
        assert call.expanded
        assert "boom" in screen_text(pilot.app)

    drive(make_app(project, mode=None, tools={"expand": "fail"}), steps)


def test_thought_keeps_its_geometry_when_focused(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        thought = await conversation.post(AgentThought("[b]Checking[/]"))
        response = await conversation.post(AgentResponse("Done"))
        await pilot.pause(0.1)
        assert [line.strip() for line in lines(thought)] == ["Thought", "[b]Checking[/]"]
        assert response.region.y - thought.region.bottom == 1
        before = thought.region, thought.content_region, thought.styles.border_title_color
        thought.focus()
        await pilot.pause(0.1)
        assert (thought.region, thought.content_region) == before[:2]
        # Focus is visible
        assert thought.styles.border_title_color != before[2]

    drive(make_app(project, mode=None), steps)


def test_thought_title_shows_focus_in_light_column(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        assert conversation.has_class("-column")
        thought = await conversation.post(AgentThought("Checking"))
        await pilot.pause(0.1)
        before = thought.styles.border_title_color
        thought.focus()
        await pilot.pause(0.1)
        focus = Color.parse(pilot.app.get_css_variables()["ui-focus"])
        assert thought.styles.border_title_color == focus != before

    drive(make_app(project, mode=None, theme="textual-light"), steps)


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("width", [4, 6, 7, 8, 9, 10, 20])
def test_failed_label_has_priority_on_narrow_rows(project, width, expanded):
    async def steps(pilot) -> None:
        call = await pilot.app.screen.conversation.post(tool_call("failed"))
        await pilot.pause(0.1)
        row = call.tool_call_header_content
        style = call.visual_style
        rules = (
            {"text_wrap": "wrap", "text_overflow": "fold"}
            if expanded
            else {"text_wrap": "nowrap", "text_overflow": "ellipsis"}
        )
        height = row.get_height(rules, width)
        options = RenderOptions(lambda _: style, rules)
        strips = row.render_strips(width, height, style, options)
        assert len(strips) == height
        assert all(strip.cell_length == width for strip in strips)
        if width >= 6:
            assert "failed" in strips[0].text
        if expanded:
            shown = "".join("".join(strip.text for strip in strips).split())
            assert "".join(call.tool_call["title"].split()) in shown.replace(
                "failed", ""
            )
        assert row.render_strips(width, 0, style, options) == []

    drive(make_app(project, mode=None), steps)


def test_thought_is_shown_in_full_and_maximizes(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        thought = await conversation.post(AgentThought("\n\n".join("abcdefghijkl")))
        # All of it is shown, so the mouse wheel scrolls the conversation
        await wait_for(pilot, lambda: thought.size.height >= 23)
        assert thought.max_scroll_y == 0 and not thought.allow_vertical_scroll
        for _ in range(3):
            await thought.append_fragment("\n\nmore")
        await wait_for(pilot, lambda: thought.size.height >= 29)
        app.screen.maximize(thought)
        await wait_for(pilot, lambda: thought.is_maximized)
        await thought.append_fragment("\n\nmore" * 30)
        await wait_for(pilot, lambda: thought.max_scroll_y > 0)
        await thought.append_fragment("\n\nlast")
        await wait_for(pilot, lambda: "last" in screen_text(app))
        app.screen.minimize()
        await wait_for(pilot, lambda: not thought.is_maximized)
        await pilot.pause(0.3)
        assert thought.scroll_y == 0 and thought.max_scroll_y == 0
        height = thought.size.height
        await thought.append_fragment("\n\nafter")
        await wait_for(pilot, lambda: thought.size.height == height + 2)
        assert thought.scroll_y == 0 and not thought.is_anchored

    drive(make_app(project, mode=None), steps)


def test_thoughts_setting(project):
    async def steps(pilot) -> None:
        thought = await pilot.app.screen.conversation.post(AgentThought("Checking"))
        assert thought.display
        pilot.app.settings.set("agent.thoughts", False)
        await pilot.pause(0.1)
        assert not thought.display

    drive(make_app(project, mode=None), steps)


def test_user_message_is_raised_and_response_is_not(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        user = await conversation.post(UserInput("Hello"))
        response = await conversation.post(AgentResponse("Hello"))
        await pilot.pause(0.1)
        raised = Color.parse(pilot.app.get_css_variables()["ui-raised"])
        assert user.styles.background == raised
        assert response.styles.background.a == 0
        assert response.styles.border_top[0] == ""

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("theme", THEMES)
def test_conversation_colors(project, theme):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        assert conversation.has_class("-column")
        user = await conversation.post(UserInput("Hello"))
        thought = await conversation.post(AgentThought("Checking"))
        call = await conversation.post(tool_call("completed"))
        await pilot.pause(0.1)
        muted = [
            thought,
            call.query_one(ToolCallHeader),
            conversation.query_one("#info-container CondensedPath"),
            conversation.query_one("#info-container StatusLine"),
        ]
        for widget in muted:
            assert flat_contrast(widget) >= TEXT_CONTRAST
        # A user message stands out from the column
        assert user.background_colors[1] != conversation.background_colors[1]
        # Shell mode and agent mode have different borders
        container = conversation.prompt.query_one("#prompt-container")
        conversation.prompt.prompt_text_area.focus()
        await pilot.pause(0.1)
        agent_border = container.styles.border_top
        conversation.prompt.shell_mode = True
        await pilot.pause(0.1)
        assert container.styles.border_top != agent_border
        assert "$" in "".join(lines(container))

    drive(make_app(project, mode=None, theme=theme), steps)


@pytest.mark.parametrize("theme", ["tokyo-night", "textual-light"])
def test_path_outside_project_is_shown_as_error(project, theme):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        path = conversation.query_one("#info-container CondensedPath")
        await pilot.pause()
        normal = path.styles.color
        conversation.working_directory = str(project.parent)
        await pilot.pause(0.1)
        assert path.styles.color != normal
        error = Color.parse(pilot.app.get_css_variables()["error"])
        red, green, blue = path.styles.color.rgb
        assert red > green and red > blue, error

    drive(make_app(project, mode=None, theme=theme), steps)


def test_block_cursor_follows_blocks(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        blocks = [
            await conversation.post(UserInput("Hello")),
            await conversation.post(AgentThought("Checking")),
            await conversation.post(tool_call("completed")),
        ]
        await pilot.pause(0.2)
        for block in reversed(blocks):
            await pilot.press("alt+up")
            await wait_for(
                pilot,
                lambda: (
                    conversation.cursor.region.y == block.region.y
                    and conversation.cursor.region.height == block.region.height
                ),
            )
            assert conversation.cursor.region.right == block.region.x - (
                1 if isinstance(block, ToolCall) else 0
            )

    drive(make_app(project, mode=None), steps)


def test_follow_after_cursor_at_bottom(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await conversation.post(UserInput("Hello"))
        await conversation.post(
            AgentResponse("\n\n".join(f"line {index}" for index in range(25)))
        )
        await pilot.pause(0.2)
        assert window.max_scroll_y > 0
        assert window.scroll_y == window.max_scroll_y
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_offset != -1)
        await pilot.press("alt+down")
        await wait_for(pilot, lambda: conversation.cursor_offset == -1)
        await pilot.pause(0.3)
        await conversation.post(
            AgentResponse("\n\n".join(f"more {index}" for index in range(25)))
        )
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        assert window.is_anchored

    drive(make_app(project, mode=None), steps, (80, 24))


def test_deferred_prune_runs_on_manual_return_to_bottom(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        first = await conversation.post(UserInput("first"))
        block = await conversation.post(
            AgentResponse("\n\n".join(f"init {index}" for index in range(20)))
        )
        await conversation.post(
            AgentResponse("\n\n".join(f"tail {index}" for index in range(20)))
        )
        await pilot.pause(0.2)
        window.scroll_to(y=block.virtual_region.y, animate=False)
        await pilot.pause(0.2)
        assert window.scroll_y < window.max_scroll_y
        top = block.region.y

        for batch in range(4):
            await conversation.post(
                AgentResponse(
                    "\n\n".join(f"batch {batch} line {index}" for index in range(25))
                )
            )
        await pilot.pause(0.2)
        assert first.is_attached
        assert block.region.y == top

        window.scroll_to(y=window.max_scroll_y, animate=False)
        await wait_for(pilot, lambda: not first.is_attached)

    drive(
        make_app(project, mode=None, ui={"prune_low_mark": 100, "prune_excess": 20}),
        steps,
        (80, 24),
    )


def test_clear_command_prunes_while_scrolled_up(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        for batch in range(4):
            await conversation.post(
                AgentResponse("\n\n".join(f"line {batch}-{index}" for index in range(15)))
            )
        await pilot.pause(0.2)
        assert window.max_scroll_y > 0
        window.scroll_to(y=0, animate=False)
        await pilot.pause(0.1)
        assert window.scroll_y < window.max_scroll_y

        assert await conversation.slash_command("/toad:clear")
        await pilot.pause(0.2)
        assert not conversation.contents.children
        assert window.is_anchored
        assert not window._anchor_released

    drive(make_app(project, mode=None), steps, (80, 24))


def test_prune_keeps_pending_and_in_progress_tools_only(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        first = await conversation.post(UserInput("first"))
        pending = await conversation.post(tool_call("pending", call_id="call-pending"))
        running = await conversation.post(
            tool_call("in_progress", call_id="call-running")
        )
        done = await conversation.post(tool_call("completed", call_id="call-done"))
        for batch in range(4):
            await conversation.post(
                AgentResponse(
                    "\n\n".join(f"fill {batch} line {index}" for index in range(25))
                )
            )
        # Not always in the same pass
        await wait_for(pilot, lambda: not first.is_attached)
        await wait_for(pilot, lambda: not done.is_attached)
        assert pending.is_attached
        assert running.is_attached

        await running.update_tool_call({**running.tool_call, "status": "completed"})
        await conversation.post(
            AgentResponse("\n\n".join(f"after {index}" for index in range(80)))
        )
        await wait_for(pilot, lambda: not running.is_attached)
        assert pending.is_attached

    drive(
        make_app(project, mode=None, ui={"prune_low_mark": 100, "prune_excess": 20}),
        steps,
        (80, 24),
    )


def test_clear_command_that_removes_nothing_leaves_the_reader(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await conversation.post(
            AgentResponse("\n\n".join(f"line {index}" for index in range(60)))
        )
        await wait_for(pilot, lambda: window.max_scroll_y > 20)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        window.scroll_to(y=5, animate=False)
        await wait_for(pilot, lambda: window.scroll_y == 5)
        assert await conversation.slash_command("/toad:clear 5000")
        await pilot.pause(0.3)
        assert window.scroll_y == 5

    drive(make_app(project, mode=None), steps, (80, 24))


def test_submit_drops_a_stale_block_cursor(project):
    """A block that was clicked earlier does not turn pruning off."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        first = await conversation.post(UserInput("first"))
        conversation.cursor_offset = 0
        conversation.refresh_block_cursor()
        await pilot.pause(0.1)
        conversation.post_message(messages.UserInputSubmitted("next", False))
        await wait_for(pilot, lambda: conversation.cursor_offset == -1)
        await conversation.post(
            AgentResponse("\n\n".join(f"line {index}" for index in range(80)))
        )
        await wait_for(pilot, lambda: not first.is_attached)

    drive(
        make_app(project, mode=None, ui={"prune_low_mark": 100, "prune_excess": 20}),
        steps,
        (80, 24),
    )


@pytest.mark.parametrize("end", ["turn_over", "agent_fail"])
def test_unfinished_tool_can_be_cleared_after_the_turn(project, end):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        pending = await conversation.post(tool_call("pending"))
        conversation.turn = "agent"
        await conversation.slash_command("/toad:clear")
        await pilot.pause(0.2)
        assert pending.is_attached
        if end == "turn_over":
            await conversation.agent_turn_over("cancelled")
        else:
            await conversation.on_agent_fail(AgentFail("gone"))
        # A later turn does not protect it again
        conversation.turn = "agent"
        await conversation.slash_command("/toad:clear")
        await wait_for(pilot, lambda: not pending.is_attached)

    drive(make_app(project, mode=None), steps)


def test_clear_keeps_the_block_being_read_in_place(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        blocks = [
            await conversation.post(
                AgentResponse("\n\n".join(f"{block}-{index}" for index in range(20)))
            )
            for block in range(4)
        ]
        await wait_for(pilot, lambda: window.max_scroll_y > 100)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        target = blocks[2].virtual_region.y + 3
        window.scroll_to(y=target, animate=False)
        await wait_for(pilot, lambda: window.scroll_y == target)
        top = blocks[2].region.y
        assert await conversation.slash_command("/toad:clear 60")
        await wait_for(pilot, lambda: not blocks[0].is_attached)
        await pilot.pause(0.3)
        assert blocks[2].region.y == top

    drive(make_app(project, mode=None), steps, (80, 24))


def test_keys_on_a_thought_scroll_the_conversation(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await fill(pilot, conversation)
        thought = await conversation.post(AgentThought("Checking"))
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        thought.focus(scroll_visible=False)
        await wait_for(pilot, lambda: thought.has_focus)
        end = window.max_scroll_y
        await pilot.press("pageup")
        await wait_for(pilot, lambda: window.scroll_y < end)
        await pilot.press("home")
        await wait_for(pilot, lambda: window.scroll_y == 0)

    drive(make_app(project, mode=None), steps)


async def fill(pilot, conversation, count: int = 60) -> AgentResponse:
    """Post a block taller than the window."""
    response = await conversation.post(
        AgentResponse("\n\n".join(f"line {no}" for no in range(count)))
    )
    window = conversation.window
    await wait_for(pilot, lambda: window.max_scroll_y > 0)
    await pilot.pause(0.2)
    return response


async def scroll_up(pilot, window) -> int:
    await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
    top = int(window.max_scroll_y) - 10
    window.scroll_to(y=top, animate=False)
    await wait_for(pilot, lambda: window.scroll_y == top)
    return top


def test_new_output_is_counted_for_a_reader(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window, new_output = conversation.window, conversation.new_output
        await fill(pilot, conversation)
        assert not new_output.display
        top = await scroll_up(pilot, window)
        await pilot.pause(0.2)
        assert not new_output.display
        for count in (1, 2):
            await conversation.post(Note("note"))
            await wait_for(pilot, lambda: f"↓ {count} new" in screen_text(pilot.app))
        assert window.scroll_y == top
        # A block that is not shown is not counted
        pilot.app.settings.set("agent.thoughts", False)
        await conversation.post(AgentThought("hidden"))
        await pilot.pause(0.2)
        assert new_output.count == 2
        await pilot.click(new_output)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        await wait_for(pilot, lambda: not new_output.display)
        await fill(pilot, conversation)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        assert not new_output.display

    drive(make_app(project, mode=None), steps)


def test_end_returns_to_new_output(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window, new_output = conversation.window, conversation.new_output
        await fill(pilot, conversation)
        await scroll_up(pilot, window)
        await conversation.post(Note("note"))
        await wait_for(pilot, lambda: new_output.display)
        window.focus()
        await pilot.press("end")
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        await wait_for(pilot, lambda: not new_output.display)
        # Scrolling to the end does the same
        await scroll_up(pilot, window)
        await conversation.post(Note("note"))
        await wait_for(pilot, lambda: new_output.display)
        assert new_output.count == 1
        await pilot.pause(0.2)
        window.scroll_to(y=window.max_scroll_y, animate=False)
        await wait_for(pilot, lambda: not new_output.display)
        await fill(pilot, conversation)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)

    drive(make_app(project, mode=None), steps)


def test_a_growing_block_is_new_output(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window, new_output = conversation.window, conversation.new_output
        await conversation.post_agent_response("\n\n".join(map(str, range(60))))
        await wait_for(pilot, lambda: window.max_scroll_y > 0)
        top = await scroll_up(pilot, window)
        await conversation.post_agent_response("\n\nmore" * 5)
        await wait_for(pilot, lambda: "↓ new output" in screen_text(pilot.app))
        assert window.scroll_y == top
        assert await conversation.slash_command("/toad:clear")
        await wait_for(pilot, lambda: not new_output.display)

    drive(make_app(project, mode=None), steps)


def test_output_does_not_move_the_block_cursor(project):
    """Even for the last block, with the end of the conversation in view."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await fill(pilot, conversation)
        block = await conversation.post(Note("note"))
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block is block)
        await pilot.pause(0.3)
        top = block.region.y
        for _ in range(3):
            await conversation.post(Note("more\n" * 10))
        await pilot.pause(0.3)
        assert block.region.y == top
        assert conversation.new_output.count == 3
        # Leaving the cursor at the end follows again
        for _ in range(4):
            await pilot.press("alt+down")
        await wait_for(pilot, lambda: conversation.cursor_offset == -1)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)
        assert not conversation.new_output.display
        await fill(pilot, conversation)
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)

    drive(make_app(project, mode=None), steps)


def test_block_cursor_cleared_at_the_end_follows_again(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await fill(pilot, conversation)
        await conversation.post(Note("note"))
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_offset != -1)
        await pilot.pause(0.3)
        window.scroll_to(y=window.max_scroll_y, animate=False)
        await pilot.pause(0.2)
        assert window._anchor_released
        conversation.cursor_offset = -1
        await wait_for(pilot, lambda: not window._anchor_released)

    drive(make_app(project, mode=None), steps)


def test_an_expanded_tool_call_out_of_view_is_new_output(project):
    def data(lines: int, status: str = "in_progress") -> dict:
        text = "\n".join(f"output {no}" for no in range(lines))
        content = [{"type": "content", "content": {"type": "text", "text": text}}]
        return {
            "toolCallId": "call",
            "title": "Run",
            "status": status,
            "content": content,
        }

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window, new_output = conversation.window, conversation.new_output
        pilot.app.settings.set("tools.expand", "always")
        await fill(pilot, conversation)
        conversation.post_message(acp_messages.ToolCall(data(1)))
        await pilot.pause(0.3)
        await scroll_up(pilot, window)
        window.scroll_to(y=0, animate=False)
        # A change of status only is not output
        update = data(1, "completed")
        conversation.post_message(acp_messages.ToolCallUpdate(update, update))
        await pilot.pause(0.5)
        assert not new_output.display
        update = data(20)
        conversation.post_message(acp_messages.ToolCallUpdate(update, update))
        await wait_for(pilot, lambda: new_output.display)
        assert new_output.count == 0
        conversation.focus_prompt()
        await wait_for(pilot, lambda: not new_output.display)
        # A call above the reader is not below it
        await fill(pilot, conversation, 100)
        await scroll_up(pilot, window)
        update = data(3, "completed")
        conversation.post_message(acp_messages.ToolCallUpdate(update, update))
        await pilot.pause(0.5)
        assert not new_output.display

    drive(make_app(project, mode=None), steps)


def test_late_update_does_not_split_the_response(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        data = {"toolCallId": "call", "title": "Edit", "status": "completed"}
        conversation.post_message(acp_messages.ToolCall(data))
        await wait_for(pilot, lambda: len(conversation.contents.children) == 1)
        assert await conversation.slash_command("/toad:clear")
        await wait_for(pilot, lambda: not conversation.contents.children)
        response = await conversation.post_agent_response("one ")
        conversation.post_message(acp_messages.ToolCallUpdate(data, data))
        await pilot.pause(0.3)
        assert await conversation.post_agent_response("two") is response

    drive(make_app(project, mode=None), steps)


def test_moving_from_a_terminal_to_a_block_keeps_the_focus(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await fill(pilot, conversation)
        block = await conversation.post(Note("note"))
        terminal = await conversation.new_terminal()
        terminal.display = True
        terminal.focus()
        await wait_for(pilot, lambda: terminal.has_focus)
        conversation.action_cursor_up()
        conversation.action_cursor_up()
        await wait_for(pilot, lambda: conversation.window.has_focus)
        await pilot.pause(0.3)
        assert conversation.window.has_focus
        assert conversation.cursor_block is block
        # With no block cursor the prompt gets the focus
        conversation.focus_prompt()
        terminal.focus()
        await wait_for(pilot, lambda: terminal.has_focus)
        await pilot.press("escape", "escape")
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        # Another widget keeps the focus the user gave it
        thought = await conversation.post(AgentThought("Checking"))
        terminal.focus()
        await wait_for(pilot, lambda: terminal.has_focus)
        thought.focus()
        await pilot.pause(0.3)
        assert thought.has_focus
        # The end of a command that does not have the focus leaves it alone
        terminal.finalize()
        await pilot.pause(0.3)
        assert thought.has_focus

    drive(make_app(project, mode=None), steps)


def test_the_prompt_gets_the_focus_when_a_command_ends(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await fill(pilot, conversation)
        for end in ("finalize", "hide", "remove"):
            terminal = await conversation.new_terminal()
            terminal.display = True
            terminal.focus()
            await wait_for(pilot, lambda: terminal.has_focus)
            if end == "finalize":
                terminal.finalize()
            elif end == "hide":
                terminal.display = False
            else:
                await terminal.remove()
            await wait_for(
                pilot, lambda: conversation.prompt.prompt_text_area.has_focus
            )

    drive(make_app(project, mode=None), steps)


def test_a_terminal_in_the_background_does_not_take_the_focus(project):
    from toad.widgets.terminal import Terminal

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        await fill(pilot, conversation)
        terminal = await conversation.new_terminal()
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.window.has_focus)
        conversation.on_terminal_alternate_screen_(
            Terminal.AlternateScreenChanged(terminal, enabled=False)
        )
        await pilot.pause(0.3)
        assert conversation.window.has_focus

    drive(make_app(project, mode=None), steps)


def test_leaving_a_terminal_does_not_move_a_reader(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        await fill(pilot, conversation)
        top = await scroll_up(pilot, window)
        conversation._leave_terminal()
        await pilot.pause(0.5)
        assert window.scroll_y == top
        assert conversation.prompt.prompt_text_area.has_focus
        window.anchor()
        conversation._leave_terminal()
        await wait_for(pilot, lambda: window.scroll_y == window.max_scroll_y)

    drive(make_app(project, mode=None), steps)


def test_late_update_does_not_bring_back_a_removed_call(project):
    from toad.widgets.tool_call import ToolCall

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation

        def calls() -> list[ToolCall]:
            return list(conversation.contents.query_children(ToolCall))

        data = {"toolCallId": "call", "title": "Edit", "status": "completed"}
        conversation.post_message(acp_messages.ToolCall(data))
        await wait_for(pilot, lambda: len(calls()) == 1)
        assert await conversation.slash_command("/toad:clear")
        await wait_for(pilot, lambda: not calls())
        update = {**data, "sessionUpdate": "tool_call_update"}
        conversation.post_message(acp_messages.ToolCallUpdate(data, update))
        await pilot.pause(0.3)
        assert not calls()
        # A new call may use the same id
        conversation.post_message(acp_messages.ToolCall(data))
        await wait_for(pilot, lambda: len(calls()) == 1)
        other = {**data, "toolCallId": "first seen in an update"}
        conversation.post_message(acp_messages.ToolCallUpdate(other, update))
        await wait_for(pilot, lambda: len(calls()) == 2)

    drive(make_app(project, mode=None), steps)


def test_automatic_expand_follows_the_status(project):
    """Until the user expands or collapses the call."""
    text = [{"type": "content", "content": {"type": "text", "text": "output"}}]

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        call = await conversation.post(tool_call("failed", content=text))
        call.tool_call["kind"] = "execute"
        await call.update_tool_call({**call.tool_call})
        await wait_for(pilot, lambda: call.expanded)
        await call.update_tool_call({**call.tool_call, "status": "completed"})
        await wait_for(pilot, lambda: not call.expanded)
        call.expand_block()
        await call.update_tool_call({**call.tool_call, "status": "in_progress"})
        await pilot.pause(0.1)
        assert call.expanded

    drive(make_app(project, mode=None), steps)


def test_prune_keeps_tail_after_running_tools_exceeding_high_mark(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        old = await conversation.post(Note("old line\n" * 10))
        tool_text = "\n".join(f"tool line {index}" for index in range(30))
        running_tools = []
        for index in range(6):
            call = tool_call(
                "in_progress",
                title=f"Tool {index}",
                content=[{"type": "content", "content": {"type": "text", "text": tool_text}}],
                call_id=f"running-{index}",
            )
            call.expanded = True
            running_tools.append(await conversation.post(call))
        await pilot.pause(0.2)
        assert sum(tool.outer_size.height for tool in running_tools) > 100

        user = await conversation.post(UserInput("my new prompt"))
        response = await conversation.post(AgentResponse("my new response"))
        await wait_for(pilot, lambda: not old.is_attached)
        assert all(tool.is_attached for tool in running_tools)
        assert user.is_attached
        assert response.is_attached

        # A single active tool followed by multiple older notes still prunes excess
        # older notes above the low_mark tail while keeping the newest prompt.
        for tool in running_tools:
            await tool.update_tool_call({**tool.tool_call, "status": "completed"})
            tool.expanded = False
        lead_tool = await conversation.post(
            tool_call("in_progress", title="Lead tool", call_id="lead-tool")
        )
        old_notes = [
            await conversation.post(Note(f"batch {batch}\n" * 60))
            for batch in range(4)
        ]
        latest = await conversation.post(UserInput("latest prompt"))
        await wait_for(pilot, lambda: not old_notes[0].is_attached)
        assert lead_tool.is_attached
        assert latest.is_attached

    drive(
        make_app(project, mode=None, ui={"prune_low_mark": 80, "prune_excess": 20}),
        steps,
        (80, 24),
    )


def test_prune_preserves_cursor_block_child_on_surviving_response(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        old_blocks = [
            await conversation.post(Note(f"old {batch}\n" * 20))
            for batch in range(6)
        ]
        response = await conversation.post(
            AgentResponse("first paragraph\n\nsecond paragraph\n\nthird paragraph")
        )
        await pilot.pause(0.2)
        assert len(response.children) == 3
        target_paragraph = response.children[1]

        await pilot.press("alt+up")
        await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block_child is target_paragraph)
        assert conversation.cursor_block is response
        assert conversation.cursor.follow_widget is target_paragraph

        assert await conversation.slash_command("/toad:clear 40")
        await pilot.pause(0.2)
        assert not old_blocks[0].is_attached
        assert response.is_attached
        assert conversation.cursor_block is response
        assert conversation.cursor_offset == conversation.contents.displayed_children.index(
            response
        )
        assert conversation.cursor_block_child is target_paragraph
        assert conversation.cursor.follow_widget is target_paragraph
        assert conversation.cursor.visible

    drive(make_app(project, mode=None), steps, (80, 24))


def test_clear_command_preserves_running_tools_and_updates_in_place(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        old_note = await conversation.post(Note("old line\n" * 15))
        done = await conversation.post(tool_call("completed", call_id="done-1"))
        active_payload = {
            "sessionUpdate": "tool_call",
            "toolCallId": "active-1",
            "title": "Running tool",
            "kind": "read",
            "status": "in_progress",
            "content": [],
        }
        pending_payload = {
            "sessionUpdate": "tool_call",
            "toolCallId": "pending-1",
            "title": "Pending tool",
            "kind": "read",
            "status": "pending",
            "content": [],
        }
        conversation.post_message(acp_messages.ToolCall(active_payload))
        conversation.post_message(acp_messages.ToolCall(pending_payload))
        await wait_for(
            pilot, lambda: len(list(conversation.contents.query(ToolCall))) == 3
        )
        await pilot.pause(0.1)
        window.scroll_to(y=0, animate=False)
        await pilot.pause(0.1)

        assert await conversation.slash_command("/toad:clear")
        await wait_for(pilot, lambda: not old_note.is_attached and not done.is_attached)
        await pilot.pause(0.1)

        remaining_tools = list(conversation.contents.query(ToolCall))
        assert [t.tool_call["toolCallId"] for t in remaining_tools] == [
            "active-1",
            "pending-1",
        ]
        assert window.is_anchored
        assert not window._anchor_released

        active_widget = remaining_tools[0]
        completed_payload = {**active_payload, "status": "completed"}
        conversation.post_message(
            acp_messages.ToolCallUpdate(
                completed_payload,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "active-1",
                    "status": "completed",
                },
            )
        )
        await wait_for(
            pilot, lambda: active_widget.tool_call["status"] == "completed"
        )
        assert list(conversation.contents.query(ToolCall)) == remaining_tools

    drive(make_app(project, mode=None), steps, (80, 24))


def test_prune_low_mark_zero_preserves_running_tools_on_check_prune(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        active_payload = {
            "sessionUpdate": "tool_call",
            "toolCallId": "cfg-active",
            "title": "Active tool",
            "kind": "read",
            "status": "in_progress",
            "content": [],
        }
        conversation.post_message(acp_messages.ToolCall(active_payload))
        await wait_for(
            pilot, lambda: len(list(conversation.contents.query(ToolCall))) == 1
        )
        active_widget = conversation.contents.query_one(ToolCall)

        first_note = await conversation.post(Note("fill line\n" * 40))
        await wait_for(pilot, lambda: not first_note.is_attached)
        assert active_widget.is_attached
        assert list(conversation.contents.query(ToolCall)) == [active_widget]

        completed_payload = {**active_payload, "status": "completed"}
        conversation.post_message(
            acp_messages.ToolCallUpdate(
                completed_payload,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "cfg-active",
                    "status": "completed",
                },
            )
        )
        await wait_for(
            pilot, lambda: active_widget.tool_call["status"] == "completed"
        )
        second_note = await conversation.post(Note("after line\n" * 40))
        await wait_for(
            pilot,
            lambda: not active_widget.is_attached and not second_note.is_attached,
        )

    drive(
        make_app(project, mode=None, ui={"prune_low_mark": 0, "prune_excess": 20}),
        steps,
        (80, 24),
    )


def test_prune_keeps_surviving_middle_cursor_block_in_view(project):
    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        window = conversation.window
        old_blocks = [
            await conversation.post(Note(f"old {batch}\n" * 30))
            for batch in range(5)
        ]
        response = await conversation.post(AgentResponse("p1\n\np2\n\np3"))
        tail = await conversation.post(Note("tail\n" * 60))
        await pilot.pause(0.2)
        assert len(response.children) == 3
        target_paragraph = response.children[1]

        for _ in range(3):
            await pilot.press("alt+up")
        await wait_for(pilot, lambda: conversation.cursor_block_child is target_paragraph)

        await conversation.prune_window(120, 120)
        await pilot.pause(0.1)
        assert not old_blocks[0].is_attached
        assert old_blocks[3].is_attached
        assert response.is_attached
        assert tail.is_attached
        p2_y = target_paragraph.virtual_region.y + response.virtual_region.y
        assert window.scroll_y <= p2_y < window.scroll_y + window.scrollable_content_region.height
        assert not (window.is_anchored and not window._anchor_released)

        assert await conversation.slash_command("/toad:clear 80")
        await pilot.pause(0.1)
        assert not old_blocks[3].is_attached
        assert response.is_attached
        assert tail.is_attached
        assert conversation.cursor_block is response
        assert conversation.cursor_block_child is target_paragraph
        assert conversation.cursor.follow_widget is target_paragraph
        assert conversation.cursor.visible

        p2_y = target_paragraph.virtual_region.y + response.virtual_region.y
        viewport_top = window.scroll_y
        viewport_bottom = window.scroll_y + window.scrollable_content_region.height
        assert viewport_top <= p2_y < viewport_bottom
        assert not (window.is_anchored and not window._anchor_released)

    drive(make_app(project, mode=None), steps, (80, 24))


def test_text_selection(project):
    async def steps(pilot) -> None:
        app = pilot.app
        conversation = app.screen.conversation
        await conversation.post(UserInput("Hello"))
        thought = await conversation.post(AgentThought("Checking"))
        await conversation.post(tool_call("completed"))
        response = await conversation.post(AgentResponse("Done"))
        await pilot.pause(0.2)
        # Drag from the second letter of the thought to the second of the response,
        # which is not included
        await pilot.mouse_down(thought, offset=(2, 1))
        await pilot.hover(response, offset=(2, 0))
        await pilot.mouse_up(response, offset=(2, 0))
        await pilot.pause(0.1)
        selected = app.screen.get_selected_text()
        assert selected.split() == ["hecking", "D"]

    drive(make_app(project, mode=None), steps)


# --- Prompt -------------------------------------------------------------------------


def test_prompt_and_info_row_are_one_unit(project):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        container = prompt.query_one("#prompt-container")
        info = prompt.query_one("#info-container")
        await pilot.pause()
        assert info.region.y == container.region.bottom
        # A request is a card above the prompt, which stays where it was
        prompt.ask(Ask("Run the tests?", PERMISSION_OPTIONS))
        question = prompt.query_one(Question)
        await wait_for(pilot, lambda: question.display)
        await pilot.pause(0.1)
        assert info.region.y == container.region.bottom
        assert question.region.bottom == container.region.y
        assert prompt.query_one("#text-prompt").display
        pilot.app.terminal_alert(False)

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize(
    "ui",
    [{}, {"footer": False}, {"info-bar": False}, {"compact-input": True}],
)
def test_request_leaves_the_prompt_as_it_was(project, ui):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        container = prompt.query_one("#prompt-container")
        await pilot.pause()
        margin, border = container.styles.margin, container.styles.border_top
        prompt.ask(Ask("Run?", PERMISSION_OPTIONS, partial(Static, "rm -rf build")))
        await wait_for(pilot, lambda: prompt.query_one(Question).display)
        await pilot.pause(0.1)
        assert container.styles.margin == margin
        assert container.styles.border_top == border
        assert prompt.prompt_text_area.has_focus
        pilot.app.terminal_alert(False)

    drive(make_app(project, mode=None, ui=ui), steps)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("compact", [False, True])
def test_prompt_at_every_size(project, size, compact):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        container = prompt.query_one("#prompt-container")
        info = prompt.query_one("#info-container")
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await pilot.press(*"zqj")
        await pilot.pause(0.1)
        assert "❯ zqj" in "".join(lines(container))
        assert container.region.height == (1 if compact else 3)
        assert info.region.y == container.region.bottom
        assert "project" in lines(info)[0]

    app = make_app(project, mode=None, ui={"compact-input": compact})
    drive(app, steps, size)


@pytest.mark.parametrize("compact", [False, True])
def test_hidden_info_bar_leaves_room_above_footer(project, compact):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        container = screen.query_one("#prompt-container")
        await pilot.pause()
        gap = screen.query_one(Footer).region.y - container.region.bottom
        assert gap == (0 if compact else 1)

    app = make_app(project, mode=None, ui={"info-bar": False, "compact-input": compact})
    drive(app, steps)


def test_hidden_footer_and_status_settings(project):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        info = screen.query_one("#info-container")
        await pilot.pause()
        assert info.region.bottom == pilot.app.size.height
        assert not screen.query("StatusLine").first().display
        assert not screen.query("AgentInfo").first().display

    ui = {"footer": False, "status-line": False, "agent-title": False}
    drive(make_app(project, mode=None, ui=ui), steps)


def test_key_hints(project):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await pilot.pause()
        text = screen_text(pilot.app)
        assert "! shell  / commands  @ files" in text
        assert not set(EMOJI) & set(str(prompt.prompt_text_area.placeholder))
        prompt.shell_mode = True
        await pilot.pause()
        assert "esc prompt mode" in screen_text(pilot.app)

    drive(make_app(project, mode=None), steps)


async def type_text(pilot, text: str) -> None:
    for character in text:
        await pilot.press("space" if character == " " else character)
    await pilot.pause()


@pytest.mark.parametrize(
    "sentence",
    [
        "open the config and fix the port",
        "python tests are failing",
        "git history looks wrong",
        "rm the old tests and rewrite them",
        "$HOME is wrong",
    ],
)
def test_sentence_stays_a_prompt(project, sentence):
    """A first word that is also a command does not start shell mode."""

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, sentence)
        assert prompt.text == sentence
        assert not prompt.shell_mode

    drive(make_app(project, mode=None), steps)


def test_exclamation_mark_starts_shell_mode(project):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!ls")
        assert prompt.shell_mode
        assert prompt.text == "ls"
        # Only at the first column
        prompt.shell_mode = False
        prompt.prompt_text_area.clear()
        await type_text(pilot, "wow!")
        assert not prompt.shell_mode
        assert prompt.text == "wow!"

    drive(make_app(project, mode=None), steps)


def test_enter_runs_what_is_typed_in_shell_mode(project):
    """Enter does not accept a suggestion; right and tab do."""
    from toad.messages import UserInputSubmitted

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        text_area = prompt.prompt_text_area
        await wait_for(pilot, lambda: prompt.has_focus_within)
        submitted: list[tuple[str, bool]] = []
        post_message = text_area.post_message

        def record(message) -> bool:
            if isinstance(message, UserInputSubmitted):
                submitted.append((message.body, message.shell))
                return True
            return post_message(message)

        text_area.post_message = record
        text_area.agent_ready = True

        await type_text(pilot, "!git")
        text_area.suggestion = " status"
        await pilot.press("right")
        await pilot.pause()
        assert prompt.text == "git status"

        text_area.clear()
        await type_text(pilot, "git")
        text_area.suggestion = " log"
        await pilot.press("tab")
        await pilot.pause()
        assert prompt.text == "git log"

        text_area.clear()
        await type_text(pilot, "git")
        text_area.suggestion = " push"
        await pilot.press("enter")
        await pilot.pause()
        assert submitted == [("git", True)]
        assert prompt.text == ""

    drive(make_app(project, mode=None), steps)


def test_tab_completes_a_command_from_history(project):
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!py")
        assert prompt.prompt_text_area.suggestion == "thon"
        await pilot.press("tab")
        await pilot.pause()
        assert prompt.text == "python"

    drive(make_app(project, mode=None), steps)


def test_tab_completes_paths_despite_a_history_suggestion(project):
    """After the first word, tab is path completion."""
    (project / "notes.txt").write_text("")

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        text_area = prompt.prompt_text_area
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!cat no")
        text_area.suggestion = "thing from history"
        await pilot.press("tab")
        await wait_for(pilot, lambda: prompt.text.strip() == "cat notes.txt")

    drive(make_app(project, mode=None), steps)


def test_right_accepts_a_path_with_a_space_as_one_argument(project):
    (project / "report final").write_text("")
    (project / "report draft").write_text("")

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        text_area = prompt.prompt_text_area
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!cat rep")
        await pilot.press("tab")
        await wait_for(pilot, lambda: bool(text_area.suggestion) or "report" in prompt.text)
        if not text_area.suggestion:
            await pilot.press("tab")
            await wait_for(pilot, lambda: bool(text_area.suggestion))
        await pilot.press("right")
        await pilot.pause()
        assert prompt.text in ("cat report\\ final", "cat report\\ draft")
        assert text_area.suggestions is None

    drive(make_app(project, mode=None), steps)


def test_right_escapes_shell_characters_in_a_path(project):
    (project / "cost$HOME a").write_text("")
    (project / "cost$HOME b").write_text("")

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        text_area = prompt.prompt_text_area
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!cat co")
        text_area.suggestions = ["st$HOME a", "st$HOME b"]
        text_area.suggestion = "st$HOME a"
        await pilot.press("right")
        await pilot.pause()
        assert prompt.text == "cat cost\\$HOME\\ a"

    drive(make_app(project, mode=None), steps)


def test_right_moves_the_cursor_inside_the_line(project):
    """A suggestion is accepted only with the cursor at the end."""

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        text_area = prompt.prompt_text_area
        await wait_for(pilot, lambda: prompt.has_focus_within)
        await type_text(pilot, "!git")
        text_area.move_cursor((0, 1))
        text_area.suggestion = " status"
        await pilot.press("right")
        await pilot.pause()
        assert prompt.text == "git"
        assert text_area.cursor_location == (0, 2)

    drive(make_app(project, mode=None), steps)


def test_footer_fits_at_80_columns(project):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        await wait_for(pilot, lambda: screen.conversation.prompt.has_focus_within)
        await pilot.pause(0.2)
        footer = screen.query_one(Footer)
        text = lines(footer)[0]
        for description in ("Send", "Line", "Sidebar", "Sessions", "Help", "Settings"):
            assert description in text
        assert footer.max_scroll_x == 0
        # Keys that are not in the footer are in the help panel
        await pilot.press("f1")
        await pilot.resize_terminal(140, 200)
        await pilot.pause(0.5)
        text = screen_text(pilot.app)
        # Wide descriptions wrap in the panel
        for word in ("Block", "Focus", "Complete"):
            assert word in text

    drive(make_app(project, mode=None), steps, (80, 24))


# --- Tabs -------------------------------------------------------------------------


def test_tab_state_glyphs(project):
    async def steps(pilot) -> None:
        tabs = pilot.app.screen.query_one(SessionsTabs)
        for state, label in (
            ("busy", "● [b]x[/]"),
            ("asking", "❯ [b]x[/]"),
            ("idle", "○ [b]x[/]"),
        ):
            session = SessionDetails(0, "session-9", title="[b]x[/]", state=state)
            assert tabs.render_session_label(session).plain == label

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("value, offset", [("always", 1), ("never", 0)])
def test_throbber_is_below_the_session_bar(project, value, offset):
    async def steps(pilot) -> None:
        screen = pilot.app.screen
        await pilot.pause()
        throbber = screen.query_one("#throbber", Throbber)
        tabs = screen.query_one(SessionsTabs)
        screen.conversation.busy_count = 1
        await pilot.pause()
        assert tabs.display is (value == "always")
        assert throbber.styles.offset.y.value == offset
        assert throbber.region.y == offset
        if value == "always":
            assert "New Session" in lines(tabs)[0]
            assert throbber.region.y == tabs.region.bottom - 1

    drive(make_app(project, mode=None, ui={"sessions-bar": value}), steps)


# --- Everything --------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["tokyo-night", "textual-light", "ansi-dark", "ansi-light"])
@pytest.mark.parametrize("size", SIZES)
def test_no_emoji_on_screen(project, theme, size):
    async def steps(pilot) -> None:
        app = pilot.app
        if theme.startswith("ansi"):
            app.theme = theme
        conversation = app.screen.conversation
        await conversation.post(UserInput("Hello"))
        await conversation.post(AgentThought("Checking"))
        for status in ("completed", "pending", "in_progress", "failed"):
            await conversation.post(tool_call(status, call_id=f"call-{status}"))
        await pilot.pause(0.2)
        # The cursor rail is drawn with a half block
        assert not (set(EMOJI) - {"▌"}) & set(screen_text(app))

    settings = {} if theme.startswith("ansi") else {"theme": theme}
    drive(make_app(project, mode=None, **settings), steps, size)


def test_request_shows_command_in_full(project):
    """An inline approval is not narrowed or cut off by the sidebar."""

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        request(conversation, TEXT_CONTENT, "execute")
        question = conversation.prompt.query_one(Question)
        await focus_request(pilot, question)
        await pilot.pause(0.2)
        assert question.region.x < 10
        assert question.region.width > 70

    drive(make_app(project, mode=None), steps, (80, 24))


@pytest.mark.parametrize("size", [(99, 30), (80, 24)])
def test_request_waits_behind_open_sidebar_overlay(project, size):
    """A request does not take the keyboard from the sidebar either."""

    async def steps(pilot) -> None:
        screen = pilot.app.screen
        conversation = screen.conversation
        side_bar = screen.query_one(SideBar)
        await wait_for(pilot, lambda: conversation.prompt.has_focus_within)
        await pilot.press("ctrl+b")
        await wait_for(pilot, lambda: side_bar.region.x == 0)
        future = request(conversation, TEXT_CONTENT, "execute")
        question = conversation.prompt.query_one(Question)
        await wait_for(pilot, lambda: question.display)
        await pilot.pause(0.2)
        assert side_bar.has_focus_within and not future.done()
        await pilot.press("escape")
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        await focus_request(pilot, question)
        await wait_for(pilot, lambda: side_bar.region.right <= 0)
        await pilot.pause(0.2)
        text = screen_text(pilot.app)
        for shown in ("rm -rf build", *(option.text for option in PERMISSION_OPTIONS)):
            assert shown in text

    drive(make_app(project, mode=None), steps, size)
