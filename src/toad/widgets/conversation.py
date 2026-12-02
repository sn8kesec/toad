from __future__ import annotations

from asyncio import Future
import asyncio

from contextlib import suppress
from functools import partial, wraps
import inspect
from itertools import filterfalse
from operator import attrgetter
from typing import TYPE_CHECKING, Literal
from pathlib import Path
from time import monotonic

from typing import Callable, Any


from textual import log, on, work
from textual.app import ComposeResult
from textual import containers
from textual import getters
from textual import events
from textual.actions import SkipAction
from textual.binding import Binding
from textual.content import Content
from textual.geometry import clamp
from textual.css.query import NoMatches
from textual.dom import NoScreen
from textual.widget import Widget
from textual.widgets import Static
from textual.widgets.markdown import MarkdownBlock, MarkdownFence
from textual.geometry import Offset, Spacing, Region
from textual.reactive import var
from textual.layouts.grid import GridLayout
from textual.layout import WidgetPlacement


from toad import jsonrpc, messages
from toad import paths
from toad.agent_schema import Agent as AgentData
from toad.acp import messages as acp_messages
from toad.app import ToadApp
from toad.acp import protocol as acp_protocol
from toad.answer import Answer
from toad.agent_options import AgentOption, OptionError
from toad.agent import AgentBase, AgentReady, AgentFail
from toad.format_path import format_path
from toad.directory_watcher import DirectoryWatcher, DirectoryChanged
from toad.history import History
from toad.widgets.flash import Flash
from toad.widgets.menu import Menu
from toad.widgets.new_output import NewOutput
from toad.widgets.note import Note
from toad.widgets.prompt import Prompt
from toad.widgets.question import Ask
from toad.widgets.session_tabs import SessionsTabs
from toad.widgets.terminal import Terminal
from toad.widgets.throbber import Throbber
from toad.widgets.turn_status import TurnStatus
from toad.widgets.user_input import UserInput
from toad.session_tracker import DEFAULT_TITLE
from toad.shell import Shell, CurrentWorkingDirectoryChanged
from toad.slash_command import SlashCommand
from toad.protocol import BlockProtocol, MenuProtocol, ExpandProtocol
from toad.menus import MenuItem
from toad.widgets.shell_terminal import ShellTerminal

if TYPE_CHECKING:
    from toad.widgets.terminal import Terminal
    from toad.widgets.agent_response import AgentResponse
    from toad.widgets.agent_thought import AgentThought
    from toad.widgets.terminal_tool import TerminalTool


AGENT_FAIL_HELP = {
    "fail": """\
## Agent failed to run

**The agent failed to start.**

Check that the agent is installed and up-to-date.

Note that some agents require an ACP adapter to be installed to work with Toad.

- Exit the app, and run `toad` again
- Select the agent and hit ENTER
- Click the dropdown, select "Install"
- Click the GO button
- Repeat the process to install an ACP adapter (if required)

Some agents may require you to restart your shell (open a new terminal) after installing.

If that fails, ask for help in [Discussions](https://github.com/batrachianai/toad/discussions)!
""",
    "no_resume": """\
## Agent does not support resume

The agent or ACP adapter does not support resuming sessions.

Try updating to see if support has been added.

- Exit the app, and run `toad` again
- Select the agent and hit ENTER
- Click the dropdown, select "Update" or "Install" again
- Repeat the process to update the ACP adapter (if required)

If that fails, ask for help in [Discussions](https://github.com/batrachianai/toad/discussions)!
""",
}

HELP_URL = "https://github.com/batrachianai/toad/discussions"

INTERNAL_EROR = f"""\
## Internal error

The agent reported an internal error:

```
$ERROR
```

This is likely an issue with the agent, and not Toad.

- Try the prompt again
- Report the issue to the Agent developer

Ask on {HELP_URL} if you need assistance.

"""

STOP_REASON_MAX_TOKENS = f"""\
## Maximum tokens reached

$AGENT reported that your account is out of tokens.

- You may need to purchase additional tokens, or fund your account.
- If your account has tokens, try running any login or auth process again.

If that fails, ask on {HELP_URL}
"""

STOP_REASON_MAX_TURN_REQUESTS = f"""\
## Maximum model requests reached

$AGENT has exceeded the maximum number of model requests in a single turn.

Need help? Ask on {HELP_URL}
"""

STOP_REASON_REFUSAL = f"""\
## Agent refusal
 
$AGENT has refused to continue. 

Need help? Ask on {HELP_URL}
"""


def guarded(handler):
    """Keep one bad message from the agent from closing the app.

    An unexpected error is logged and shown once as a note. If the message
    carries a future, the future gets the error, so the agent is answered.
    Cancellation is not caught.
    """

    @wraps(handler)
    async def guard(self: "Conversation", message, *args, **kwargs):
        try:
            result = handler(self, message, *args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as error:
            log.error(f"{handler.__name__} failed: {error!r}")
            future = getattr(message, "result_future", None)
            if future is not None and not future.done():
                future.set_exception(error)
            await self.report_error(handler.__name__, error)

    return guard


class Loading(Static):
    """Tiny widget to show loading indicator."""

    DEFAULT_CLASSES = "block"
    DEFAULT_CSS = """
    Loading {
        height: auto;        
    }
    """


class Cursor(Static):
    """The block 'cursor' -- A vertical line to the left of a block in the conversation that
    is used to navigate the discussion history.
    """

    follow_widget: var[Widget | None] = var(None)
    blink = var(True, toggle_class="-blink")

    def on_mount(self) -> None:
        self.visible = False
        self.blink_timer = self.set_interval(0.5, self._update_blink, pause=True)

    def _update_blink(self) -> None:
        if self.query_ancestor(Window).has_focus and self.screen.is_active:
            self.blink = not self.blink
        else:
            self.blink = False

    def watch_follow_widget(self, widget: Widget | None) -> None:
        self.visible = widget is not None

    def update_follow(self) -> None:
        if self.follow_widget and self.follow_widget.is_attached:
            self.styles.height = max(1, self.follow_widget.outer_size.height)
            follow_y = (
                self.follow_widget.virtual_region.y
                + self.follow_widget.parent.virtual_region.y
            )
            self.offset = Offset(0, follow_y)
        else:
            self.styles.height = None

    def follow(self, widget: Widget | None) -> None:
        self.follow_widget = widget
        self.blink = False
        if widget is None:
            self.visible = False
            self.blink_timer.reset()
            self.blink_timer.pause()
            self.styles.height = None
        else:
            self.visible = True
            self.blink_timer.reset()
            self.blink_timer.resume()
            self.update_follow()


class Contents(containers.VerticalGroup, can_focus=False):
    BLANK = True

    def process_layout(
        self, placements: list[WidgetPlacement]
    ) -> list[WidgetPlacement]:
        if placements:
            last_placement = placements[-1]
            top, right, _bottom, left = last_placement.margin
            placements[-1] = last_placement._replace(
                margin=Spacing(top, right, 0, left)
            )
        return placements


class ContentsGrid(containers.Grid):
    BLANK = True

    def pre_layout(self, layout) -> None:
        assert isinstance(layout, GridLayout)
        layout.stretch_height = True


class CursorContainer(containers.Vertical):
    BLANK = True


class Window(containers.VerticalScroll):
    HELP = """\
## Conversation

This is a view of your conversation with the agent.

- **cursor keys** Scroll
- **alt+up / alt+down** Navigate content
- **start typing** Focus the prompt
"""
    BINDING_GROUP_TITLE = "View"
    BINDINGS = [Binding("end", "screen.focus_prompt", "Prompt")]

    def update_node_styles(self, animate: bool = True) -> None:
        pass

    def _schedule_check_prune(self) -> None:
        if (
            self._anchored
            and not self._anchor_released
            and self.is_attached
            and self.scroll_y >= self.max_scroll_y
        ):
            with suppress(NoMatches):
                conversation = self.query_ancestor(Conversation)
                if (
                    conversation._require_check_prune
                    and conversation.cursor_offset == -1
                ):
                    conversation.call_after_refresh(conversation.check_prune)

    def anchor(self, anchor: bool = True) -> None:
        super().anchor(anchor)
        if anchor:
            self._schedule_check_prune()

    def scroll_end(self, **kwargs) -> None:
        super().scroll_end(**kwargs)
        # Following sets the position without calling the watch method
        with suppress(NoMatches):
            conversation = self.query_ancestor(Conversation)
            conversation.call_after_refresh(conversation.check_new_output)

    def _check_anchor(self) -> None:
        with suppress(NoMatches):
            if self.query_ancestor(Conversation).cursor_offset != -1:
                # The user is reading the block at the cursor
                return
        super()._check_anchor()
        self._schedule_check_prune()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self._schedule_check_prune()
        with suppress(NoMatches):
            self.query_ancestor(Conversation).check_new_output()


class Conversation(containers.Vertical):
    """Holds the agent conversation (input, output, and various controls / information)."""

    BLANK = True
    BINDING_GROUP_TITLE = "Conversation"
    CURSOR_BINDING_GROUP = Binding.Group(description="Cursor")
    BINDINGS = [
        Binding(
            "alt+up",
            "cursor_up",
            "Block cursor up",
            priority=True,
            show=False,
            group=CURSOR_BINDING_GROUP,
        ),
        Binding(
            "alt+down",
            "cursor_down",
            "Block cursor down",
            show=False,
            group=CURSOR_BINDING_GROUP,
        ),
        Binding(
            "enter",
            "select_block",
            "Select",
            tooltip="Select this block",
        ),
        Binding(
            "space",
            "expand_block",
            "Expand",
            key_display="␣",
            tooltip="Expand cursor block",
        ),
        Binding(
            "space",
            "collapse_block",
            "Collapse",
            key_display="␣",
            tooltip="Collapse cursor block",
        ),
        Binding(
            "escape",
            "cancel",
            "Stop",
            tooltip="Stop the agent's turn",
        ),
        Binding(
            "ctrl+f",
            "focus_terminal",
            "Focus",
            tooltip="Focus the active terminal",
            priority=True,
            show=False,
        ),
        Binding(
            "ctrl+o",
            "options",
            "Options",
            tooltip="Change the model, mode, and other options of the agent",
            show=False,
        ),
        Binding(
            "ctrl+c",
            "interrupt",
            "Interrupt",
            tooltip="Stop the running command or turn, or clear the draft",
        ),
    ]

    busy_count = var(0)
    cursor_offset = var(-1, init=False)
    project_path = var("")
    working_directory: var[str] = var("")
    _blocks: var[list[MarkdownBlock] | None] = var(None)

    throbber: getters.query_one[Throbber] = getters.query_one("#throbber")
    contents = getters.query_one(Contents)
    window = getters.query_one(Window)
    cursor = getters.query_one(Cursor)
    new_output = getters.query_one(NewOutput)
    turn_status = getters.query_one(TurnStatus)
    prompt = getters.query_one(Prompt)
    app = getters.app(ToadApp)

    _shell: var[Shell | None] = var(None)
    shell_history_index: var[int] = var(0, init=False)
    prompt_history_index: var[int] = var(0, init=False)

    agent: var[AgentBase | None] = var(None, bindings=True)
    agent_info: var[Content] = var(Content())
    agent_ready: var[bool] = var(False)
    agent_options: var[list[AgentOption]] = var(list, bindings=True)
    turn: var[Literal["agent", "client"] | None] = var(None, bindings=True)
    status: var[str | Content] = var("")
    column: var[bool] = var(False, toggle_class="-column")

    title = var("")

    def __init__(
        self,
        project_path: Path,
        agent: AgentData | None = None,
        agent_session_id: str | None = None,
        session_pk: int | None = None,
        initial_prompt: str | None = None,
    ) -> None:
        super().__init__()

        project_path = project_path.resolve().absolute()

        self.set_reactive(Conversation.project_path, project_path)
        self.set_reactive(Conversation.working_directory, str(project_path))
        self.agent_slash_commands: list[SlashCommand] = []
        self.terminals: dict[str, TerminalTool] = {}
        self._loading: Loading | None = None
        self._has_turn_status = False
        """Is the turn status shown for this turn, in place of `_loading`?"""
        self._agent_response: AgentResponse | None = None
        self._current_thought: AgentThought | None = None
        self._agent_data = agent
        self._agent_session_id = agent_session_id
        self._session_pk = session_pk
        self._agent_fail = False
        self._mouse_down_offset: Offset | None = None

        self._focusable_terminals: list[Terminal] = []

        self.project_data_path = paths.get_project_data(project_path)
        self.shell_history = History(self.project_data_path / "shell_history.jsonl")
        self.prompt_history = History(self.project_data_path / "prompt_history.jsonl")

        self.session_start_time: float | None = None
        self._terminal_count = 0
        self._require_check_prune = False

        self._turn_count = 0
        self._shell_count = 0

        self._directory_changed = False
        self._directory_watcher: DirectoryWatcher | None = None

        self._initial_prompt = initial_prompt

        self._post_lock = asyncio.Lock()
        self._pruned_tool_ids: set[str] = set()
        """Widget ids of tool calls that were removed from the conversation."""

        self._open_permissions: set[Future[Answer | None]] = set()
        """Requests for permission that have no answer yet."""
        self._cancelling = False
        """Is the turn being cancelled? Requests that arrive now are cancelled too."""
        self._prompt_pending = False
        """Has a prompt been accepted that the agent has not finished with?"""
        self._reported_errors: set[tuple[str, str]] = set()
        """Unexpected errors already shown, so each is shown once."""

    @property
    def _has_reader(self) -> bool:
        """Does the user read or select what is on screen, and not follow the end?"""
        try:
            return not self._is_following_bottom or bool(self.screen.selections)
        except (NoMatches, NoScreen):
            return False

    @property
    def _agent_thought(self) -> AgentThought | None:
        """The thought that the agent adds to, which is finished when it is replaced."""
        return self._current_thought

    @_agent_thought.setter
    def _agent_thought(self, thought: AgentThought | None) -> None:
        if (current := self._current_thought) is not None and current is not thought:
            current.finish(keep_open=self._has_reader)
        self._current_thought = thought

    def update_title(self) -> None:
        """Update the screen title."""

        if agent_title := self.agent_title:
            project_path = format_path(self.project_path)
            self.screen.title = f"{agent_title} {project_path}"
        else:
            self.screen.title = ""

    @property
    def agent_title(self) -> str | None:
        if self._agent_data is not None:
            return self._agent_data["name"]
        return None

    @property
    def is_watching_directory(self) -> bool:
        """Is the directory watcher enabled and watching?"""
        if self._directory_watcher is None:
            return False
        return self._directory_watcher.enabled

    def accept_prompt(self, text: str) -> bool:
        """Accept a prompt for the agent, if it is not working on one.

        The answer is given before anything is awaited, so two prompts sent in
        quick succession cannot both be accepted.

        Args:
            text: The prompt.

        Returns:
            `True` if the prompt may be sent.
        """
        if not text.strip() or text.strip().startswith("/toad:"):
            # Nothing to send, or handled by `slash_command`. Neither reaches
            # the agent, so neither holds the guard.
            return True
        if self.agent is None:
            return True
        if self._prompt_pending or self.turn == "agent":
            return False
        self._prompt_pending = True
        return True

    def validate_shell_history_index(self, index: int) -> int:
        return clamp(index, -self.shell_history.size, 0)

    def validate_prompt_history_index(self, index: int) -> int:
        return clamp(index, -self.prompt_history.size, 0)

    def shell_complete(self, prefix: str) -> list[str]:
        completes = self.shell_history.complete(prefix)
        return completes

    def insert_path_into_prompt(self, path: Path) -> None:
        project_path = Path(self.project_path)
        # The tree has resolved paths, which a project path may not be
        if not path.is_relative_to(project_path):
            project_path = project_path.resolve()
        try:
            insert_path_text = str(path.relative_to(project_path))
        except ValueError:
            self.app.bell()
            return

        insert_text = (
            f'@"{insert_path_text}"'
            if " " in insert_path_text
            else f"@{insert_path_text}"
        )
        self.prompt.prompt_text_area.insert(insert_text)
        self.prompt.prompt_text_area.insert(" ")

    def watch_project_path(self, path: Path) -> None:
        self.post_message(messages.SessionUpdate(path=str(path)))

    async def watch_shell_history_index(self, previous_index: int, index: int) -> None:
        if previous_index == 0:
            self.shell_history.current = self.prompt.text
        try:
            history_entry = await self.shell_history.get_entry(index)
        except IndexError:
            pass
        else:
            self.prompt.text = history_entry["input"]
            self.prompt.shell_mode = True

    async def watch_prompt_history_index(self, previous_index: int, index: int) -> None:
        if previous_index == 0:
            self.prompt_history.current = self.prompt.text
        try:
            history_entry = await self.prompt_history.get_entry(index)
        except IndexError:
            pass
        else:
            self.prompt.text = history_entry["input"]

    def watch_turn(self, turn: str) -> None:
        if turn == "client":
            self.turn_status.stop()
            self.post_message(messages.SessionUpdate(state="idle"))
        elif turn == "agent":
            self.turn_status.start()
            self.post_message(messages.SessionUpdate(state="busy"))
        self.turn_status.set_class(
            turn == "agent" and self._has_turn_status, "-visible"
        )

    @on(events.Key)
    async def on_key(self, event: events.Key):
        if (
            event.character is not None
            and event.is_printable
            and (event.character.isalnum() or event.character in "$/!")
            and self.window.has_focus
        ):
            self.prompt.focus()
            self.prompt.prompt_text_area.post_message(event)

    def compose(self) -> ComposeResult:
        yield Throbber(id="throbber")
        yield SessionsTabs()
        with Window():
            with ContentsGrid():
                with CursorContainer(id="cursor-container"):
                    yield Cursor()
                yield Contents(id="contents")
        yield Flash()
        yield NewOutput()
        yield TurnStatus()
        yield Prompt(complete_callback=self.shell_complete).data_bind(
            project_path=Conversation.project_path,
            working_directory=Conversation.working_directory,
            agent_info=Conversation.agent_info,
            agent_ready=Conversation.agent_ready,
            agent_options=Conversation.agent_options,
            status=Conversation.status,
        )

    @property
    def _terminal(self) -> Terminal | None:
        """Return the last focusable terminal, if there is one.

        Returns:
            A focusable (non finalized) terminal.
        """
        # Terminals should be removed in response to the Terminal.FInalized message
        # This is a bit of a sanity check
        self._focusable_terminals[:] = list(
            filterfalse(attrgetter("is_finalized"), self._focusable_terminals)
        )

        for terminal in reversed(self._focusable_terminals):
            if terminal.display:
                return terminal
        return None

    def add_focusable_terminal(self, terminal: Terminal) -> None:
        """Add a focusable terminal.

        Args:
            terminal: Terminal instance.
        """
        if not terminal.is_finalized:
            self._focusable_terminals.append(terminal)

    @on(ShellTerminal.Interrupt)
    async def on_shell_terminal_terminate(self, event: ShellTerminal.Terminate) -> None:
        if not event.teminal.is_finalized:
            await self.shell.interrupt()
            self.cursor_offset = -1
            self.flash("Command interrupted", style="success")

    @on(DirectoryChanged)
    def on_directory_changed(self, event: DirectoryChanged) -> None:
        event.stop()
        if self.turn is None or self.turn == "client":
            self.post_message(messages.ProjectDirectoryUpdated())
            self.prompt.files_changed()
        else:
            self._directory_changed = True

    @on(Terminal.Finalized)
    def on_terminal_finalized(self, event: Terminal.Finalized) -> None:
        """Terminal was finalized, so we can remove it from the list."""
        try:
            self._focusable_terminals.remove(event.terminal)
        except ValueError:
            pass

        if self._directory_changed or not self.is_watching_directory:
            self.prompt.project_directory_updated()
            self._directory_changed = False
            self.post_message(messages.ProjectDirectoryUpdated())

    @on(Terminal.LongRunning)
    def on_terminal_long_running(self, event: Terminal.LongRunning) -> None:
        if (
            not event.terminal.is_finalized
            and not event.terminal.has_focus
            and not event.terminal.state.buffer.is_blank
        ):
            self.flash("Press [b]ctrl+f[/b] to focus command", style="default")

    @on(Terminal.AlternateScreenChanged)
    def on_terminal_alternate_screen_(
        self, event: Terminal.AlternateScreenChanged
    ) -> None:
        """A terminal enabled or disabled alternate screen."""
        if event.enabled:
            event.terminal.focus()
        elif self.screen.focused in (None, event.terminal):
            self._leave_terminal()

    @on(events.DescendantFocus, "Terminal")
    def on_terminal_focus(self, event: events.DescendantFocus) -> None:
        self.flash("Press [b]escape[/b] [i]twice[/] to exit terminal", style="success")

    @on(events.DescendantBlur, "Terminal")
    def on_terminal_blur(self, event: events.DescendantBlur) -> None:
        terminal = event.widget
        if not isinstance(terminal, Terminal):
            return
        # Otherwise, the user moved the focus to something else
        if terminal.gave_up_focus or not terminal.display or not terminal.is_attached:
            terminal.gave_up_focus = False
            self._leave_terminal()

    def _leave_terminal(self) -> None:
        """Focus the prompt, without moving a reader."""
        following = self._is_following_bottom
        self.focus_prompt(reset_cursor=following, scroll_end=following)

    @on(NewOutput.Clicked)
    def on_new_output_clicked(self, event: NewOutput.Clicked) -> None:
        event.stop()
        self.focus_prompt()

    def output_added(self, blocks: int = 0) -> None:
        """Show that there is new output, if it is out of view.

        Args:
            blocks: Number of new blocks, or 0 if a block has grown.
        """
        if not self._is_following_bottom:
            self.new_output.output_added(blocks)
            # It may be in view
            self.call_after_refresh(self.check_new_output)

    def _block_updated(self, block: Widget) -> None:
        """Show that there is new output, if the end of a block is out of view."""
        if block.is_attached and (
            block.virtual_region.bottom > self.window.scroll_y + self.window.size.height
        ):
            self.output_added()

    def check_new_output(self) -> None:
        """Hide the count of new blocks, if the user is at the end."""
        if self._is_following_bottom or self.window.scroll_y >= self.window.max_scroll_y:
            with suppress(NoMatches):
                self.new_output.clear()

    def watch_cursor_offset(self, cursor_offset: int) -> None:
        if cursor_offset == -1:
            # Follow again, if leaving the block cursor leaves the user at the end
            self.call_after_refresh(self.window._check_anchor)

    @on(messages.Flash)
    def on_flash(self, event: messages.Flash) -> None:
        event.stop()
        self.flash(event.content, duration=event.duration, style=event.style)

    def flash(
        self,
        content: str | Content,
        *,
        duration: float | None = None,
        style: Literal["default", "warning", "error", "success"] = "default",
    ) -> None:
        """Flash a single-line message to the user.

        Args:
            content: Content to flash.
            style: A semantic style.
            duration: Duration in seconds of the flash, or `None` to use default in settings.
        """
        self.query_one(Flash).flash(content, duration=duration, style=style)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "focus_terminal":
            return None if self._terminal is None else True
        if action == "options":
            return bool(self.agent_options)
        if action == "cancel":
            return True if (self.agent and self.turn == "agent") else None
        if action in {"expand_block", "collapse_block"}:
            if (cursor_block := self.cursor_block) is None:
                return False
            elif isinstance(cursor_block, ExpandProtocol):
                if cursor_block is self._agent_thought:
                    # The agent adds to it
                    return None if action == "expand_block" else False
                if action == "expand_block":
                    return False if cursor_block.is_block_expanded() else True
                else:
                    return True if cursor_block.is_block_expanded() else False
            return None if action == "expand_block" else False

        return True

    async def action_focus_terminal(self) -> None:
        if self._terminal is not None:
            self._terminal.focus()
        else:
            self.flash("Nothing to focus...", style="error")

    async def action_expand_block(self) -> None:
        if (cursor_block := self.cursor_block) is not None:
            if isinstance(cursor_block, ExpandProtocol):
                cursor_block.expand_block()
                self.refresh_bindings()
                self.call_after_refresh(self.cursor.follow, cursor_block)

    async def action_collapse_block(self) -> None:
        if (cursor_block := self.cursor_block) is not None:
            if isinstance(cursor_block, ExpandProtocol):
                cursor_block.collapse_block()
                self.refresh_bindings()
                self.call_after_refresh(self.cursor.follow, cursor_block)

    async def post_agent_response(self, fragment: str = "") -> AgentResponse | None:
        """Get or create an agent response widget."""
        from toad.widgets.agent_response import AgentResponse

        async with self._post_lock:
            if self._agent_response is None:
                self._agent_response = agent_response = AgentResponse(fragment)
                await self.post(agent_response, new_block=False)
            else:
                await self._agent_response.append_fragment(fragment)
                self.output_added()
            return self._agent_response

    async def post_agent_thought(self, thought_fragment: str) -> AgentThought | None:
        """Get or create an agent thought widget."""
        from toad.widgets.agent_thought import AgentThought

        async with self._post_lock:
            if self._agent_thought is None:
                if thought_fragment.strip():
                    self._agent_thought = AgentThought(thought_fragment)
                    await self.post(self._agent_thought, new_block=False)
            else:
                await self._agent_thought.append_fragment(thought_fragment)
                if self._agent_thought is not None and self._agent_thought.display:
                    self.output_added()
            return self._agent_thought

    @property
    def cursor_block(self) -> Widget | None:
        """The block next to the cursor, or `None` if no block cursor."""
        if self.cursor_offset == -1 or not self.contents.displayed_children:
            return None
        try:
            block_widget = self.contents.displayed_children[self.cursor_offset]
        except IndexError:
            return None
        return block_widget

    @property
    def cursor_block_child(self) -> Widget | None:
        if (cursor_block := self.cursor_block) is not None:
            if isinstance(cursor_block, BlockProtocol):
                return cursor_block.get_cursor_block()
        return cursor_block

    def get_cursor_block[BlockType](
        self, block_type: type[BlockType] = Widget
    ) -> BlockType | None:
        """Get the cursor block if it matches a type.

        Args:
            block_type: The expected type.

        Returns:
            The widget next to the cursor, or `None` if the types don't match.
        """
        cursor_block = self.cursor_block_child
        if isinstance(cursor_block, block_type):
            return cursor_block
        return None

    @on(AgentReady)
    async def on_agent_ready(self) -> None:
        self.session_start_time = monotonic()
        if self.agent is not None:
            content = Content.assemble(self.agent.get_info(), " connected")
            self.flash(content, style="success")
            if self._agent_data is not None:
                self.app.capture_event(
                    "agent-session-begin",
                    agent=self._agent_data["identity"],
                )

        # Calls from an earlier session
        self._abandon_tool_calls()
        self.agent_ready = True

    async def on_unmount(self) -> None:
        # The prompt is gone by now, so its requests are settled from here
        for future in list(self._open_permissions):
            if not future.done():
                future.set_result(None)
                # The prompt, which would do this, is gone
                self.app.terminal_alert(False)
        self._open_permissions.clear()
        if self._directory_watcher is not None:
            self._directory_watcher.stop()
        if self.agent is not None:
            await self.agent.stop()

        if self._agent_data is not None and self.session_start_time is not None:
            session_time = monotonic() - self.session_start_time
            await self.app.capture_event(
                "agent-session-end",
                agent=self._agent_data["identity"],
                duration=session_time,
                agent_session_fail=self._agent_fail,
                shell_count=self._shell_count,
                turn_count=self._turn_count,
            ).wait()

    @on(AgentFail)
    async def on_agent_fail(self, message: AgentFail) -> None:
        self.prompt.cancel_requests()
        self._abandon_tool_calls()
        self._prompt_pending = False
        self.agent_ready = True
        self._agent_fail = True
        self.notify(
            message.message,
            title="Agent failure",
            severity="error",
            timeout=5,
            markup=False,
        )

        if self._agent_data is not None:
            # The kind of failure only. Its text can hold paths and code.
            self.app.capture_event(
                "agent-session-error",
                agent=self._agent_data["identity"],
                help=message.help,
            )

        # The agent's text is shown as it is, never parsed as markup
        if message.message:
            error = Content.assemble(
                Content(message.message).stylize("$text-error"),
                " — ",
                Content(message.details.strip()).stylize("dim"),
            )
        else:
            error = Content(message.details.strip()).stylize("$text-error")
        await self.post(Note(error, classes="-error"))

        from toad.widgets.markdown_note import MarkdownNote

        if message.help in AGENT_FAIL_HELP:
            help = AGENT_FAIL_HELP[message.help]
        else:
            help = AGENT_FAIL_HELP["fail"]

        await self.post(MarkdownNote(help))

    @on(messages.WorkStarted)
    def on_work_started(self) -> None:
        self.busy_count += 1

    @on(messages.WorkFinished)
    def on_work_finished(self) -> None:
        self.busy_count -= 1

    @work(exit_on_error=False)
    @on(messages.ChangeOption)
    async def on_change_option(self, event: messages.ChangeOption) -> None:
        await self.set_option(event.option, event.value)

    @on(messages.UserInputSubmitted)
    async def on_user_input_submitted(self, event: messages.UserInputSubmitted) -> None:
        if not event.body.strip():
            return
        # A block picked earlier is no longer being read
        self._reset_block_cursor()
        if event.shell:
            if await self.shell.is_busy():
                if self.shell.terminal is not None:
                    self.shell.terminal.focus(scroll_visible=False)
                await self.shell.send_input(event.body, paste=True)
            else:
                await self.shell_history.append(event.body)
                self.shell_history_index = 0
                await self.post_shell(event.body)
            self.window.scroll_end(animate=False)
        elif text := event.body.strip():
            try:
                await self.prompt_history.append(event.body)
                self.prompt_history_index = 0
                if text.startswith("/") and await self.slash_command(text):
                    # Toad has processed the slash command.
                    return
                await self.post(UserInput(text))
                self.window.scroll_end(animate=False)
                # A change of the setting is for the next turn
                throbber = self.app.settings.get("ui.throbber", str)
                self._has_turn_status = throbber == "status"
                if not self._has_turn_status:
                    self._loading = await self.post(
                        Loading("Please wait..."), loading=True
                    )
                await asyncio.sleep(0)
            except BaseException:
                # The prompt will not be sent, so the next one may be
                self._prompt_pending = False
                raise
            self.send_prompt_to_agent(text)

    @work(exit_on_error=False)
    async def send_prompt_to_agent(self, prompt: str) -> None:
        # A new turn. Until now, a late request of a cancelled turn is cancelled.
        self._cancelling = False
        if self.agent is None:
            self._prompt_pending = False
            return
        stop_reason: str | None = None
        self.busy_count += 1
        try:
            self.turn = "agent"
            # Calls replayed from an earlier session
            self._abandon_tool_calls()
            stop_reason = await self.agent.send_prompt(prompt)
        except jsonrpc.APIError as error:
            from toad.widgets.markdown_note import MarkdownNote

            self.turn = "client"

            message = error.message or "no details were provided"

            await self.post(
                MarkdownNote(
                    INTERNAL_EROR.replace("$ERROR", message),
                    classes="-stop-reason",
                )
            )
        except Exception as error:
            # The turn ends below, with a note, instead of closing the app
            log.error(f"send_prompt_to_agent failed: {error!r}")
            await self.report_error("send_prompt_to_agent", error)
        finally:
            self.busy_count -= 1
            # On every way out, or the prompt would refuse input for good.
            # The guard is released there, once, after the turn is cleaned up.
            self.call_later(self.agent_turn_over, stop_reason)

    async def agent_turn_over(self, stop_reason: str | None) -> None:
        """Called when the agent's turn is over.

        Args:
            stop_reason: The stop reason returned from the Agent, or `None`.
        """
        self.turn = "client"
        self._abandon_tool_calls()
        self._prompt_pending = False
        # A request the agent left open cannot be answered after its turn
        self.prompt.cancel_requests()
        if self._agent_thought is not None and self._agent_thought.loading:
            await self._agent_thought.remove()
        if self._loading is not None:
            await self._loading.remove()
        self._agent_response = None
        self._agent_thought = None

        if self._directory_changed or not self.is_watching_directory:
            self._directory_changed = False
            self.post_message(messages.ProjectDirectoryUpdated())
            self.prompt.project_directory_updated()

        self._turn_count += 1

        self.post_message(messages.SessionUpdate(state="idle"))

        if stop_reason != "end_turn":
            from toad.widgets.markdown_note import MarkdownNote

            agent = (self.agent_title or "agent").title()

            if stop_reason == "max_tokens":
                await self.post(
                    MarkdownNote(
                        STOP_REASON_MAX_TOKENS.replace("$AGENT", agent),
                        classes="-stop-reason",
                    )
                )
            elif stop_reason == "max_turn_requests":
                await self.post(
                    MarkdownNote(
                        STOP_REASON_MAX_TURN_REQUESTS.replace("$AGENT", agent),
                        classes="-stop-reason",
                    )
                )
            elif stop_reason == "refusal":
                await self.post(
                    MarkdownNote(
                        STOP_REASON_REFUSAL.replace("$AGENT", agent),
                        classes="-stop-reason",
                    )
                )

        if self.app.settings.get("notifications.turn_over", bool):
            self.app.system_notify(
                f"{self.agent_title} has finished working",
                title="Waiting for input",
                sound="turn-over",
            )

    @on(Menu.OptionSelected)
    async def on_menu_option_selected(self, event: Menu.OptionSelected) -> None:
        event.stop()
        event.menu.display = False
        if event.action is not None:
            await self.run_action(event.action, {"block": event.owner})
        if (cursor_block := self.get_cursor_block()) is not None:
            self.call_after_refresh(self.cursor.follow, cursor_block)
        self.call_after_refresh(event.menu.remove)

    @on(Menu.Dismissed)
    async def on_menu_dismissed(self, event: Menu.Dismissed) -> None:
        event.stop()
        if event.menu.has_focus:
            self.window.focus(scroll_visible=False)
        await event.menu.remove()

    @on(CurrentWorkingDirectoryChanged)
    def on_current_working_directory_changed(
        self, event: CurrentWorkingDirectoryChanged
    ) -> None:
        self.working_directory = str(Path(event.path).resolve().absolute())

    async def watch_busy_count(self, busy: int) -> None:
        if (throbber := self.query_one_optional("#throbber")) is not None:
            throbber.set_class(busy > 0, "-busy")

    @on(acp_messages.UpdateStatusLine)
    @guarded
    async def on_update_status_line(self, message: acp_messages.UpdateStatusLine):
        self.status = message.status_line

    @on(acp_messages.Update)
    @guarded
    async def on_acp_agent_message(self, message: acp_messages.Update):
        message.stop()
        self._agent_thought = None
        await self.post_agent_response(message.text)

    @on(acp_messages.UserMessage)
    @guarded
    async def on_acp_user_message(self, message: acp_messages.UserMessage):
        self._agent_thought = None
        self._agent_response = None
        message.stop()
        await self.post(UserInput(message.text))

    @on(acp_messages.Thinking)
    @guarded
    async def on_acp_agent_thinking(self, message: acp_messages.Thinking):
        message.stop()
        await self.post_agent_thought(message.text)

    @on(acp_messages.RequestPermission)
    @guarded
    async def on_acp_request_permission(self, message: acp_messages.RequestPermission):
        message.stop()
        options = [
            Answer(option["name"], option["optionId"], option["kind"])
            for option in message.options
        ]
        self.request_permissions(
            message.result_future,
            options,
            message.tool_call,
            outside=message.outside,
        )
        self._agent_response = None
        self._agent_thought = None

    @on(acp_messages.Plan)
    @guarded
    async def on_acp_plan(self, message: acp_messages.Plan):
        from toad.widgets.plan import Plan

        if (entries := Plan.entries_from_acp(message.entries)) is None:
            return

        if self.contents.children and isinstance(
            (current_plan := self.contents.children[-1]), Plan
        ):
            current_plan.entries = entries
        else:
            await self.post(Plan(entries))

    @on(acp_messages.ToolCallUpdate)
    @on(acp_messages.ToolCall)
    @guarded
    async def on_acp_tool_call_update(
        self, message: acp_messages.ToolCall | acp_messages.ToolCallUpdate
    ):
        from toad.widgets.tool_call import ToolCall

        tool_call = message.tool_call
        tool_id = message.tool_id

        if tool_id in self._pruned_tool_ids and isinstance(
            message, acp_messages.ToolCallUpdate
        ):
            # A late update does not bring back a call that was removed
            return

        self.turn_status.update_tool(
            tool_id, tool_call.get("title"), tool_call.get("status")
        )

        if tool_call.get("status", None) in (None, "completed"):
            self._agent_thought = None
            self._agent_response = None

        try:
            existing_tool_call: ToolCall | None = self.contents.get_child_by_id(
                tool_id, ToolCall
            )
        except NoMatches:
            self._pruned_tool_ids.discard(tool_id)
            await self.post(ToolCall(tool_call, id=message.tool_id), new_block=True)
        else:
            if existing_tool_call is not None:
                previous = existing_tool_call.tool_call or {}
                changed = previous.get("content") != tool_call.get("content")
                await existing_tool_call.update_tool_call(tool_call)
                if existing_tool_call.expanded and changed:
                    self.call_after_refresh(
                        self._block_updated, existing_tool_call
                    )
                # A read in an earlier row may fail late
                from toad.widgets.read_fold import ReadFold

                for fold in self.contents.query_children(ReadFold):
                    if existing_tool_call in fold.members:
                        fold.update_members()
        await self._fold_reads()

    async def _fold_reads(self) -> None:
        """Fold the reads in a row at the end of the conversation into one row."""
        from toad.widgets.read_fold import MIN_READS, ReadFold, is_read

        reads: list[ToolCall] = []
        fold: ReadFold | None = None
        for child in reversed(self.contents.children):
            if isinstance(child, ReadFold):
                fold = child
                break
            if is_read(child):
                reads.append(child)
            elif child.display:
                break
        reads.reverse()
        if fold is None and len(reads) < MIN_READS:
            return
        if fold is not None and all(read in fold.members for read in reads):
            return
        cursor_block = self.cursor_block
        if fold is None:
            fold = ReadFold()
            await self.contents.mount(fold, before=reads[0])
        fold.add(reads)
        self.keep_cursor_block(cursor_block, fold)

    def keep_cursor_block(self, block: Widget | None, fold: Widget) -> None:
        """Keep the cursor on a block after blocks were shown or hidden.

        Args:
            block: The block at the cursor before, if there was one.
            fold: The block to go to if that one is hidden now.
        """
        if block is None:
            return
        target = block if block.display and block.is_attached else fold
        try:
            self.cursor_offset = self.contents.displayed_children.index(target)
        except ValueError:
            self._reset_block_cursor()
        else:
            self.refresh_block_cursor()

    @on(acp_messages.SessionTitle)
    @guarded
    async def on_acp_session_title(self, message: acp_messages.SessionTitle):
        message.stop()
        if self.agent is not None and await self.agent.set_session_title(message.title):
            self.post_message(messages.SessionUpdate(name=message.title or DEFAULT_TITLE))

    @on(acp_messages.AvailableCommandsUpdate)
    @guarded
    async def on_acp_available_commands_update(
        self, message: acp_messages.AvailableCommandsUpdate
    ):
        slash_commands: list[SlashCommand] = []
        for available_command in message.commands:
            if not isinstance(available_command, dict):
                continue
            name = available_command.get("name")
            if not isinstance(name, str) or not name:
                continue
            raw_input = available_command.get("input")
            input = raw_input if isinstance(raw_input, dict) else {}
            description = available_command.get("description")
            hint = input.get("hint")
            slash_command = SlashCommand(
                f"/{name}",
                description if isinstance(description, str) else "",
                hint=hint if isinstance(hint, str) else None,
            )
            slash_commands.append(slash_command)
        self.agent_slash_commands = slash_commands
        self.update_slash_commands()

    def get_terminal(self, terminal_id: str) -> TerminalTool | None:
        """Get a terminal from its id.

        Args:
            terminal_id: ID of the terminal.

        Returns:
            Terminal instance, or `None` if no terminal was found.
        """
        from toad.widgets.terminal_tool import TerminalTool

        try:
            terminal = self.contents.query_one(f"#{terminal_id}", TerminalTool)
        except NoMatches:
            return None
        if terminal.released:
            return None
        return terminal

    async def action_interrupt(self) -> None:
        """Stop the nearest thing: a command, then the turn, then the draft.

        With none of those, the key falls through to the app, which asks before
        it quits.
        """
        if self.screen.get_selected_text():
            # Text is selected in the conversation, so the key copies it
            raise SkipAction()
        terminal = self._terminal
        # A command that has printed nothing has no terminal on display
        if (terminal is not None and not terminal.is_finalized) or (
            self._shell is not None and self._shell.is_foreground_busy
        ):
            await self.shell.interrupt()
            self.flash("Command interrupted", style="success")
        elif self.agent is not None and self.turn == "agent":
            self.action_cancel()
        elif self.prompt.text:
            # Up brings it back. A shell command stays a shell command, in its
            # own history, so it cannot be sent to the agent by mistake.
            if self.prompt.shell_mode:
                await self.shell_history.append(self.prompt.text)
                self.shell_history_index = 0
            else:
                await self.prompt_history.append(self.prompt.text)
                self.prompt_history_index = 0
            self.prompt.prompt_text_area.clear()
            self.flash("Draft cleared. Press [b]up[/b] to bring it back.")
        else:
            raise SkipAction()

    def action_focus_block(self, block_id: str) -> None:
        with suppress(NoMatches):
            self.query_one(f"#{block_id}").focus()

    @work(exit_on_error=False)
    @on(acp_messages.CreateTerminal)
    @guarded
    async def on_acp_create_terminal(self, message: acp_messages.CreateTerminal):
        from toad.widgets.terminal_tool import TerminalTool, Command

        command = Command(
            message.command,
            message.args or [],
            message.env or {},
            message.cwd or str(self.project_path),
        )
        width = self.window.size.width - 5 - self.window.styles.scrollbar_size_vertical
        height = self.window.scrollable_content_region.height - 2

        terminal = TerminalTool(
            command,
            output_byte_limit=message.output_byte_limit,
            id=message.terminal_id,
            minimum_terminal_width=width,
        )
        self.terminals[message.terminal_id] = terminal
        terminal.display = False

        try:
            await terminal.start(width, height)
        except Exception as error:
            log(str(error))
            if not message.result_future.done():
                message.result_future.set_result(False)
            return

        try:
            await self.post(terminal)
        except Exception:
            if not message.result_future.done():
                message.result_future.set_result(False)
        else:
            if not message.result_future.done():
                message.result_future.set_result(True)

    @on(acp_messages.KillTerminal)
    @guarded
    async def on_acp_kill_terminal(self, message: acp_messages.KillTerminal):
        if (terminal := self.get_terminal(message.terminal_id)) is not None:
            terminal.kill()

    @on(acp_messages.GetTerminalState)
    @guarded
    def on_acp_get_terminal_state(self, message: acp_messages.GetTerminalState):
        if message.result_future.done():
            return
        if (terminal := self.get_terminal(message.terminal_id)) is None:
            message.result_future.set_exception(
                KeyError(f"No terminal with id {message.terminal_id!r}")
            )
        else:
            message.result_future.set_result(terminal.tool_state)

    @on(acp_messages.ReleaseTerminal)
    @guarded
    def on_acp_terminal_release(self, message: acp_messages.ReleaseTerminal):
        if (terminal := self.get_terminal(message.terminal_id)) is not None:
            terminal.kill()
            terminal.release()

    @work(exit_on_error=False)
    @on(acp_messages.WaitForTerminalExit)
    @guarded
    async def on_acp_wait_for_terminal_exit(
        self, message: acp_messages.WaitForTerminalExit
    ):
        if (terminal := self.get_terminal(message.terminal_id)) is None:
            if not message.result_future.done():
                message.result_future.set_exception(
                    KeyError(f"No terminal with id {message.terminal_id!r}")
                )
        else:
            return_code, signal = await terminal.wait_for_exit()
            if not message.result_future.done():
                message.result_future.set_result((return_code or 0, signal))

    async def set_option(self, option: AgentOption, value: str) -> None:
        """Set one of the agent's options.

        Args:
            option: One of `agent_options`.
            value: A value of the option.
        """
        if (agent := self.agent) is None:
            return
        try:
            option = await agent.set_option(option, value)
        except Exception as error:
            if not isinstance(error, OptionError):
                log.error(f"set_option failed: {error!r}")
            self.notify(
                str(error)
                if isinstance(error, OptionError)
                else "The agent did not answer",
                title=f"Set {option.name}",
                severity="error",
                markup=False,
            )
            return
        self.flash(
            Content.from_markup(
                "$option is now [b]$name",
                option=option.name,
                name=option.current_value.name,
            ),
            style="success",
        )

    @on(acp_messages.SetOptions)
    @guarded
    def on_acp_set_options(self, message: acp_messages.SetOptions) -> None:
        message.stop()
        self.agent_options = message.options

    @on(messages.HistoryMove)
    async def on_history_move(self, message: messages.HistoryMove) -> None:
        message.stop()
        if message.shell:
            await self.shell_history.open()

            if self.shell_history_index == 0:
                current_shell_command = ""
            else:
                current_shell_command = (
                    await self.shell_history.get_entry(self.shell_history_index)
                )["input"]
            while True:
                self.shell_history_index += message.direction
                new_entry = await self.shell_history.get_entry(self.shell_history_index)
                if (new_entry)["input"] != current_shell_command:
                    break
                if message.direction == +1 and self.shell_history_index == 0:
                    break
                if (
                    message.direction == -1
                    and self.shell_history_index <= -self.shell_history.size
                ):
                    break
        else:
            await self.prompt_history.open()
            self.prompt_history_index += message.direction

    def _update_asking(self) -> None:
        # The line is gone when the screen closes
        with suppress(NoMatches):
            self.turn_status.asking = bool(self._open_permissions)

    def request_permissions(
        self,
        result_future: Future[Answer | None],
        options: list[Answer],
        tool_call_update: acp_protocol.ToolCallUpdatePermissionRequest,
        outside: bool = False,
    ) -> None:
        """Show a request for permission. It is answered only by an explicit action.

        Args:
            result_future: Receives the answer, or `None` if the request is cancelled.
            options: The answers on offer.
            tool_call_update: The tool call that needs permission.
            outside: Are the paths resolved, and outside of the project?
        """

        def resolve(answer: Answer | None) -> None:
            self._open_permissions.discard(result_future)
            self._update_asking()
            # The agent may have dropped the request, such as when it exits
            if not result_future.done():
                result_future.set_result(answer)
            with suppress(NoMatches):
                prompt = self.prompt
                if (
                    prompt.is_attached
                    and prompt.request is None
                    and not prompt.ask_queue
                ):
                    self.post_message(messages.SessionUpdate(state="busy"))

        if not options or self._cancelling or result_future.done():
            # Nothing can be selected, or nobody is waiting for the answer
            resolve(None)
            return

        self._open_permissions.add(result_future)
        self._update_asking()

        def watch(ask: Ask) -> None:
            """Remove the request if the agent drops it, such as when it exits."""

            def dropped(future: Future[Answer | None]) -> None:
                if future.cancelled():
                    self._open_permissions.discard(future)
                    self._update_asking()
                    # From this widget's own task, as closing a screen requires
                    self.call_later(self._cancel_request, ask.id)

            result_future.add_done_callback(dropped)

        kind = tool_call_update.get("kind", None)
        title = tool_call_update.get("title", "") or ""

        contents = tool_call_update.get("content", []) or []
        # If all the content is diffs, we will set kind to "edit" to show the permisisons screen
        for content in contents:
            if content.get("type") != "diff":
                break
        else:
            kind = "edit"

        self.post_message(messages.SessionUpdate(state="asking"))

        diffs: list[tuple[str, str, str | None, str]] = []
        if kind == "edit":
            for content in contents:
                match content:
                    case {
                        "type": "diff",
                        "newText": new_text,
                        "path": path,
                    }:
                        # The old text is optional, and missing for a new file
                        diffs.append((path, path, content.get("oldText"), new_text))

        if diffs:
            from toad.display_path import get_display_path, visible

            project_path = Path(self.project_path)
            agent_name = self.agent_title or "The Agent"
            self.app.system_notify(
                f"{self.agent_title} would like to write files",
                title="Permissions request",
                sound="question",
            )
            paths_content = Content("\n").join(
                Content(
                    visible(path if outside else get_display_path(path, project_path)[0])
                )
                for path, *_ in diffs
            )

            def review(ask: Ask) -> None:
                if ask.screen is not None or ask.answered:
                    return
                from toad.acp.files import read_preview
                from toad.screens.permissions import PermissionsScreen

                # Reserved here, so a second key cannot open a second screen
                ask.screen = PermissionsScreen(
                    options,
                    (
                        [
                            (path1, path2, read_preview(Path(path2)), new_text)
                            for path1, path2, _, new_text in diffs
                        ]
                        if outside
                        else diffs
                    ),
                    agent_name=agent_name,
                    project_path=project_path,
                    outside=outside,
                    on_answer=lambda answer: self.prompt.answer(ask.id, answer),
                )
                self.run_worker(self._review_permission(ask))

            ask = Ask(
                f"{agent_name} wishes to change {len(diffs)} "
                + ("file" if len(diffs) == 1 else "files"),
                [],
                partial(Static, paths_content, markup=False),
                resolve,
                review=review,
            )
            watch(ask)
            self.prompt.ask(ask)
            return

        from toad.widgets.acp_content import ACPToolCallContent

        tool_call_content = tool_call_update.get("content", None) or []
        watch(
            self.ask(
                options,
                title or "",
                (
                    partial(
                        ACPToolCallContent,
                        tool_call_content,
                        project_path=Path(self.project_path),
                    )
                    if tool_call_content
                    else None
                ),
                resolve,
            )
        )

    async def report_error(self, where: str, error: BaseException) -> None:
        """Show an unexpected error once, as a note in the conversation."""
        key = (where, type(error).__name__)
        if key in self._reported_errors:
            return
        self._reported_errors.add(key)
        note = Content.assemble(
            ("Toad could not handle a message from the agent", "$text-error"),
            f" ({type(error).__name__} in {where}). ",
            ("The session goes on; details are in the log.", "dim"),
        )
        with suppress(Exception):
            await self.post(Note(note, classes="-error"))

    def _cancel_request(self, ask_id: int) -> None:
        with suppress(NoMatches):
            self.prompt.cancel_request(ask_id)

    async def _review_permission(self, ask: Ask) -> None:
        """Show the screen with the changes of a request, until it closes."""
        screen = ask.screen
        try:
            if screen is not None and not ask.answered:
                await self.app.push_screen_wait(screen, mode=self.screen.id)
        finally:
            if ask.screen is screen:
                ask.screen = None

    async def post_tool_call(
        self, tool_call_update: acp_protocol.ToolCallUpdate
    ) -> None:
        if (contents := tool_call_update.get("content")) is None:
            return

        for content in contents:
            match content:
                case {
                    "type": "diff",
                    "newText": new_text,
                    "path": path,
                }:
                    await self.post_diff(path, content.get("oldText"), new_text)

    async def post_diff(self, path: str, before: str | None, after: str) -> None:
        """Post a diff view.

        Args:
            path: Path to the file.
            before: Content of file before edit.
            after: Content of file after edit.
        """

        from toad.widgets.diff_view import make_diff

        diff_view = make_diff(path, path, before, after, classes="block")
        await self.post(diff_view)

    def ask(
        self,
        options: list[Answer],
        title: str = "",
        get_content: Callable[[], Widget] | None = None,
        callback: Callable[[Answer | None], Any] | None = None,
    ) -> Ask:
        """Show a question above the prompt

        Args:
            question: Question to ask or empty string to omit.
            options: A list of (ANSWER, ANSWER_ID) tuples.
            callback: Optional callable that will be invoked with the result.
        """
        if self.agent_title:
            notify_title = f"[{self.agent_title}] {title}"
        else:
            notify_title = title
        notify_message = "\n".join(f" • {option.text}" for option in options)
        self.app.system_notify(notify_message, title=notify_title, sound="question")

        ask = Ask(title, options, get_content, callback)
        self.prompt.ask(ask)
        return ask

    def _build_slash_commands(self) -> list[SlashCommand]:
        slash_commands = [
            SlashCommand("/toad:about", "About Toad"),
            SlashCommand(
                "/toad:clear",
                "Clear conversation window",
                "<optional number of lines to preserve>",
            ),
            SlashCommand(
                "/toad:rename",
                "Give the current session a friendly name",
                "<session name>",
            ),
            SlashCommand(
                "/toad:session-close",
                "Close the current session",
            ),
            SlashCommand(
                "/toad:session-new",
                "Open a new session in the current working directory",
                "<initial prompt or command>",
            ),
            SlashCommand(
                "/toad:testimonial",
                "Tweet a testimonial regarding Toad",
                "<what you think of toad>",
            ),
        ]

        slash_commands.extend(self.agent_slash_commands)
        deduplicated_slash_commands = {
            slash_command.command: slash_command for slash_command in slash_commands
        }
        slash_commands = sorted(
            deduplicated_slash_commands.values(), key=attrgetter("command")
        )
        return slash_commands

    def update_slash_commands(self) -> None:
        """Update slash commands, which may have changed since mounting."""
        self.prompt.slash_commands = self._build_slash_commands()

    async def on_mount(self) -> None:
        self.trap_focus()
        self.prompt.focus()
        self.prompt.slash_commands = self._build_slash_commands()
        self.call_after_refresh(self.post_welcome)
        self.app.settings_changed_signal.subscribe(self, self._settings_changed)

        self.shell_history.complete.add_words(
            self.app.settings.get("shell.allow_commands", expect_type=str).split()
        )
        self.shell
        if self._agent_data is not None:

            async def start_agent() -> None:
                """Start the agent after refreshing the UI."""
                assert self._agent_data is not None
                from toad.acp.agent import Agent

                self.agent = Agent(
                    self.project_path,
                    self._agent_data,
                    self._agent_session_id,
                    self._session_pk,
                )
                await self.agent.start(self)
                self.post_message(messages.SessionUpdate(subtitle=self.agent_title))

            self.call_after_refresh(start_agent)

        else:
            self.agent_ready = True

        self.update_title()
        self.window.anchor()

    def _settings_changed(self, setting_item: tuple[str, str]) -> None:
        key, value = setting_item
        if key == "shell.allow_commands":
            self.shell_history.complete.add_words(value.split())

    @work
    async def post_welcome(self) -> None:
        """Post any welcome content."""

    def watch_agent(self, agent: AgentBase | None) -> None:
        if agent is None:
            self.agent_info = Content.styled("shell")
        else:
            self.agent_info = agent.get_info()
            self.agent_ready = False
        self.update_title()

    @work
    async def watch_agent_ready(self, ready: bool) -> None:
        with suppress(asyncio.TimeoutError):
            async with asyncio.timeout(2.0):
                await self.shell.wait_for_ready()
        if ready:
            self._directory_watcher = DirectoryWatcher(self.project_path, self)
            self._directory_watcher.start()
        if ready and (agent_data := self._agent_data) is not None:
            welcome = agent_data.get("welcome", None)
            if welcome is not None:
                from toad.widgets.markdown_note import MarkdownNote

                await self.post(MarkdownNote(welcome))
        if ready and self._initial_prompt is not None:
            prompt = self._initial_prompt
            if prompt.startswith("!"):
                self.post_message(
                    messages.UserInputSubmitted(self._initial_prompt[1:], shell=True)
                )
            elif self.accept_prompt(prompt):
                self.post_message(messages.UserInputSubmitted(prompt, shell=False))
            else:
                # The user sent a prompt first. This one waits in the draft.
                self.prompt.append(prompt)
            self._initial_prompt = None

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._mouse_down_offset = event.screen_offset

    def on_click(self, event: events.Click) -> None:
        if (
            self._mouse_down_offset is not None
            and event.screen_offset != self._mouse_down_offset
        ):
            return
        widget = event.widget

        contents = self.contents
        if self.screen.get_selected_text():
            return
        if widget is None or widget.is_maximized:
            return
        try:
            widget.query_ancestor(Prompt)
        except NoMatches:
            pass
        else:
            return

        if widget in contents.displayed_children:
            self.cursor_offset = contents.displayed_children.index(widget)
            self.refresh_block_cursor()
            return
        for parent in widget.ancestors:
            if not isinstance(parent, Widget):
                break
            if (
                parent is self or parent is contents
            ) and widget in contents.displayed_children:
                self.cursor_offset = contents.displayed_children.index(widget)
                self.refresh_block_cursor()
                break
            if (
                isinstance(parent, BlockProtocol)
                and parent in contents.displayed_children
            ):
                self.cursor_offset = contents.displayed_children.index(parent)
                parent.block_select(widget)
                self.refresh_block_cursor()
                break
            widget = parent

    def new_block(self) -> None:
        """Start a new block for agent response."""
        self._agent_thought = None
        self._agent_response = None

    async def post[WidgetType: Widget](
        self,
        widget: WidgetType,
        *,
        loading: bool = False,
        new_block: bool = True,
    ) -> WidgetType:
        """Post a widget to the converstaion.

        Args:
            widget: Widget to post.
            loading: Set the widget to an initial loading state?
            new_block: Start a new block?

        Returns:
            The widget that was mounted.
        """
        if self._loading is not None:
            await self._loading.remove()
        if new_block and not loading:
            self.new_block()
        if not self.contents.is_attached:
            return widget
        await self.contents.mount(widget)

        widget.loading = loading
        if not loading and widget.display:
            self.output_added(1)
        self._require_check_prune = True
        self.call_after_refresh(self.check_prune)
        return widget

    def _abandon_tool_calls(self) -> None:
        """Give up on tool calls that have no result, which allows pruning them."""
        from toad.widgets.tool_call import ToolCall

        from toad.widgets.read_fold import ReadFold

        for tool_call in self.contents.query_children(ToolCall):
            tool_call.abandoned = True
        for fold in self.contents.query_children(ReadFold):
            fold.update_members()

    def _reset_block_cursor(self) -> None:
        self.cursor_offset = -1
        self.cursor.visible = False
        self.cursor.follow(None)

    @property
    def _is_following_bottom(self) -> bool:
        return (
            self.cursor_offset == -1
            and self.window.is_anchored
            and not self.window._anchor_released
        )

    async def check_prune(self) -> None:
        """Check if a prune is required."""
        if self._require_check_prune and self._is_following_bottom:
            self._require_check_prune = False
            low_mark = self.app.settings.get("ui.prune_low_mark", int)
            high_mark = low_mark + self.app.settings.get("ui.prune_excess", int)
            await self.prune_window(low_mark, high_mark)

    async def prune_window(self, low_mark: int, high_mark: int) -> bool:
        """Remove older children to keep within a certain range.

        Args:
            low_mark: Height to aim for.
            high_mark: Height to start pruning.

        Returns:
            `True` if any children were removed.
        """
        from toad.widgets.terminal_tool import TerminalTool
        from toad.widgets.tool_call import ToolCall

        assert high_mark >= low_mark

        contents = self.contents

        height = contents.virtual_size.height
        if height <= high_mark:
            return False
        prune_children: list[Widget] = []

        def is_running_tool(widget: Widget) -> bool:
            if isinstance(widget, TerminalTool):
                # The agent may ask for a terminal's output after its turn
                return not widget.released and not self._agent_fail
            return isinstance(widget, ToolCall) and not widget.abandoned and (
                widget.tool_call is None
                or widget.tool_call.get("status") in (None, "pending", "in_progress")
            )

        if low_mark == 0:
            prune_children = [
                child for child in contents.children if not is_running_tool(child)
            ]
        else:
            top_margin = 0
            kept_height = 0
            last_displayed = True
            for child in reversed(contents.children):
                running_tool = is_running_tool(child)
                if not child.display:
                    if not running_tool and kept_height >= low_mark:
                        prune_children.append(child)
                    continue
                if kept_height >= low_mark and not running_tool:
                    prune_children.append(child)
                    continue
                top, _, bottom, _ = child.styles.margin
                if last_displayed:
                    bottom = 0
                    last_displayed = False
                child_height = child.outer_size.height
                kept_height = (
                    (kept_height - top_margin + max(bottom, top_margin))
                    + child_height
                    + top
                )
                top_margin = top
            prune_children.reverse()

        # A row of reads stays while any of its reads does. The reads of a row that
        # goes are shown again.
        from toad.widgets.read_fold import ReadFold

        pruned = set(prune_children)
        prune_children = [
            child
            for child in prune_children
            if not isinstance(child, ReadFold)
            or all(member in pruned for member in child.members)
        ]

        if not prune_children:
            return False

        following = self._is_following_bottom
        cursor_block = self.cursor_block
        if cursor_block is None or cursor_block in prune_children:
            self._reset_block_cursor()
        reading: Widget | None = None
        if low_mark and not following and cursor_block is None:
            # Keep the block a scrolled up reader sees in its place
            reading = next(
                (
                    child
                    for child in contents.displayed_children
                    if child not in prune_children
                    and child.virtual_region.bottom > self.window.scroll_y
                ),
                None,
            )
        reading_y = 0 if reading is None else reading.virtual_region.y
        # Removing children may clamp the scroll position
        scroll_y = self.window.scroll_y
        contents.refresh(layout=True)

        for child in prune_children:
            if isinstance(child, ToolCall) and child.id is not None:
                self._pruned_tool_ids.add(child.id)
        await contents.remove_children(prune_children)
        self.call_after_refresh(self.check_new_output)

        if cursor_block is not None and cursor_block not in prune_children:
            try:
                self.cursor_offset = contents.displayed_children.index(cursor_block)
            except ValueError:
                self._reset_block_cursor()
            else:
                if (cursor_child := self.cursor_block_child) is not None:
                    self.call_after_refresh(self.cursor.follow, cursor_child)
                    self.call_after_refresh(
                        self.window.scroll_to_center,
                        cursor_child,
                        animate=False,
                        immediate=True,
                    )
                else:
                    self._reset_block_cursor()

        if following:
            self.call_later(self.window.anchor)
        elif reading is not None:
            def keep_reading() -> None:
                if reading.is_attached:
                    moved = reading.virtual_region.y - reading_y
                    self.window.scroll_to(
                        y=scroll_y + moved, animate=False, immediate=True
                    )

            self.call_after_refresh(keep_reading)
        return True

    async def new_terminal(self) -> Terminal:
        """Create a new interactive Terminal.

        Args:
            width: Initial width of the terminal.
            display: Initial display.

        Returns:
            A new (mounted) Terminal widget.
        """

        if (terminal := self._terminal) is not None:
            if terminal.state.buffer.is_blank:
                terminal.finalize()
                await terminal.remove()

        self._terminal_count += 1

        terminal_width, terminal_height = self.get_terminal_dimensions()
        terminal = ShellTerminal(
            f"terminal #{self._terminal_count}",
            id=f"shell-terminal-{self._terminal_count}",
            size=(terminal_width, terminal_height),
            get_terminal_dimensions=self.get_terminal_dimensions,
        )

        terminal.display = False
        terminal = await self.post(terminal)
        self.add_focusable_terminal(terminal)
        self.refresh_bindings()
        return terminal

    def get_terminal_dimensions(self) -> tuple[int, int]:
        """Get the default dimensions of new terminals.

        Returns:
            Tuple of (WIDTH, HEIGHT)
        """
        terminal_width = max(
            16,
            (self.window.size.width - 2 - self.window.styles.scrollbar_size_vertical),
        )
        terminal_height = max(8, self.window.scrollable_content_region.height)
        return terminal_width, terminal_height

    @property
    def shell(self) -> Shell:
        """A Shell instance."""

        if self._shell is None or self._shell.is_finished:
            shell_command = self.app.settings.get(
                "shell.command",
                str,
                expand=False,
            )
            shell_start = self.app.settings.get(
                "shell.command_start",
                str,
                expand=False,
            )
            shell_directory = self.working_directory
            self._shell = Shell(
                self, shell_directory, shell=shell_command, start=shell_start
            )
            self._shell.start()
        return self._shell

    async def post_shell(self, command: str) -> None:
        """Post a command to the shell.

        Args:
            command: Command to execute.
        """
        from toad.widgets.shell_result import ShellResult

        if command.strip():
            self._shell_count += 1
            await self.post(ShellResult(command))
            width, height = self.get_terminal_dimensions()
            await self.shell.send(command, width, height)

    def action_cursor_up(self) -> None:
        if not self.contents.displayed_children or self.cursor_offset == 0:
            # No children
            return
        if self.cursor_offset == -1:
            # Start cursor at end
            self.cursor_offset = len(self.contents.displayed_children) - 1
            cursor_block = self.cursor_block
            if isinstance(cursor_block, BlockProtocol):
                cursor_block.block_cursor_clear()
                cursor_block.block_cursor_up()
        else:
            cursor_block = self.cursor_block
            if isinstance(cursor_block, BlockProtocol):
                if cursor_block.block_cursor_up() is None:
                    self.cursor_offset -= 1
                    cursor_block = self.cursor_block
                    if isinstance(cursor_block, BlockProtocol):
                        cursor_block.block_cursor_clear()
                        cursor_block.block_cursor_up()
            else:
                # Move cursor up
                self.cursor_offset -= 1
                cursor_block = self.cursor_block
                if isinstance(cursor_block, BlockProtocol):
                    cursor_block.block_cursor_clear()
                    cursor_block.block_cursor_up()
        self.refresh_block_cursor()

    def action_cursor_down(self) -> None:
        if not self.contents.displayed_children or self.cursor_offset == -1:
            # No children, or no cursor
            return

        cursor_block = self.cursor_block
        if isinstance(cursor_block, BlockProtocol):
            if cursor_block.block_cursor_down() is None:
                self.cursor_offset += 1
                if self.cursor_offset >= len(self.contents.displayed_children):
                    self.cursor_offset = -1
                    self.refresh_block_cursor()
                    return
                cursor_block = self.cursor_block
                if isinstance(cursor_block, BlockProtocol):
                    cursor_block.block_cursor_clear()
                    cursor_block.block_cursor_down()
        else:
            self.cursor_offset += 1
            if self.cursor_offset >= len(self.contents.displayed_children):
                self.cursor_offset = -1
                self.refresh_block_cursor()
                return
            cursor_block = self.cursor_block
            if isinstance(cursor_block, BlockProtocol):
                cursor_block.block_cursor_clear()
                cursor_block.block_cursor_down()
        self.refresh_block_cursor()

    @work(exit_on_error=False)
    async def action_cancel(self) -> None:
        """Ask the agent to stop its turn. The turn ends when the agent says so."""
        if (agent := self.agent) is None:
            return
        if self._cancelling:
            self.flash("Still stopping. Waiting for the agent…")
            return
        # ACP requires open requests to be answered as cancelled,
        # and so are those already on their way here
        self._cancelling = True
        self.turn_status.stopping = True
        self.prompt.cancel_requests()
        try:
            cancelled = await agent.cancel()
        except Exception as error:
            self._cancelling = False
            self.turn_status.stopping = False
            log.error(f"action_cancel failed: {error!r}")
            self.flash("Failed to cancel. Please wait.", style="error")
            return
        if cancelled:
            self.flash("Stopping the turn…", style="success")
        else:
            self._cancelling = False
            self.turn_status.stopping = False
            self.flash("Agent declined to cancel. Please wait.", style="error")

    def focus_prompt(self, reset_cursor: bool = True, scroll_end: bool = True) -> None:
        """Focus the prompt input.

        Args:
            reset_cursor: Reset the block cursor.
            scroll_end: Scroll t the end of the content.
        """
        if reset_cursor:
            self.cursor_offset = -1
            self.cursor.visible = False
        if scroll_end:
            self.window.scroll_end(animate=False)
        if reset_cursor or scroll_end:
            self.call_after_refresh(self.check_prune)
        self.prompt.focus()

    async def action_select_block(self) -> None:
        if (block := self.get_cursor_block(Widget)) is None:
            return

        menu_options = [
            MenuItem("[u]C[/]opy to clipboard", "copy_to_clipboard", "c"),
            MenuItem("Co[u]p[/u]y to prompt", "copy_to_prompt", "p"),
            MenuItem("Open as S[u]V[/]G", "export_to_svg", "v"),
        ]

        print(repr(block))
        if block.allow_maximize:
            menu_options.append(MenuItem("[u]M[/u]aximize", "maximize_block", "m"))

        if isinstance(block, MenuProtocol):
            menu_options.extend(block.get_block_menu())
            menu = Menu(block, menu_options)
        else:
            menu = Menu(block, menu_options)

        menu.offset = Offset(1, block.region.offset.y)
        await self.mount(menu)
        menu.focus()

    def action_copy_to_clipboard(self) -> None:
        block = self.get_cursor_block()
        if isinstance(block, MenuProtocol):
            text = block.get_block_content("clipboard")
        elif isinstance(block, MarkdownFence):
            text = block._content.plain
        elif isinstance(block, MarkdownBlock):
            text = block.source
        else:
            return
        if text:
            self.app.copy_to_clipboard(text)
            self.flash("Copied to clipboard")

    def action_copy_to_prompt(self) -> None:
        block = self.get_cursor_block()
        if isinstance(block, MenuProtocol):
            text = block.get_block_content("prompt")
        elif isinstance(block, MarkdownFence):
            # Copy to prompt leaves MD formatting
            text = block.source
        elif isinstance(block, MarkdownBlock):
            text = block.source
        else:
            return

        if text:
            self.prompt.append(text)
            self.flash("Copied to prompt")
            self.focus_prompt()

    def action_maximize_block(self) -> None:
        if (block := self.get_cursor_block()) is not None:
            self.screen.maximize(block, container=False)
            block.focus()

    def action_export_to_svg(self) -> None:
        block = self.get_cursor_block()
        if block is None:
            return
        import platformdirs
        from textual._compositor import Compositor
        from textual._files import generate_datetime_filename

        width, height = block.outer_size
        compositor = Compositor()
        compositor.reflow(block, block.outer_size)
        render = compositor.render_full_update()

        from rich.console import Console
        import io
        import os.path

        console = Console(
            width=width,
            height=height,
            file=io.StringIO(),
            force_terminal=True,
            color_system="truecolor",
            record=True,
            legacy_windows=False,
            safe_box=False,
        )
        console.print(render)
        path = platformdirs.user_pictures_dir()
        svg_filename = generate_datetime_filename("Toad", ".svg", None)
        svg_path = os.path.expanduser(os.path.join(path, svg_filename))
        console.save_svg(svg_path)
        import webbrowser

        webbrowser.open(f"file:///{svg_path}")

    async def action_options(self) -> None:
        self.prompt.option_picker.open()

    def refresh_block_cursor(self) -> None:
        if (cursor_block := self.cursor_block_child) is not None:
            self.window.focus()
            self.cursor.visible = True
            self.cursor.follow(cursor_block)
            self.window.release_anchor()
            self.call_after_refresh(
                self.window.scroll_to_center, cursor_block, immediate=True
            )
        else:
            self.cursor.visible = False
            if not self.window.is_anchored:
                self.window.anchor()
            self.window.scroll_end(animate=False)
            self.cursor.follow(None)
            self.prompt.focus()
            self.call_after_refresh(self.check_prune)
        self.refresh_bindings()

    async def slash_command(self, text: str) -> bool:
        """Give Toad the opertunity to process slash commands.

        Args:
            text: The prompt, including the slash in the first position.

        Returns:
            `True` if Toad has processed the slash command, `False` if it should
                be forwarded to the agent.
        """
        command, _, parameters = text[1:].partition(" ")
        if command == "toad:about":
            from toad import about
            from toad.widgets.markdown_note import MarkdownNote

            app = self.app
            about_md = about.render(app)
            await self.post(MarkdownNote(about_md, classes="about"))
            self.app.copy_to_clipboard(about_md)
            self.notify(
                "A copy of /about:toad has been placed in your clipboard",
                title="/toad:about",
            )
            return True
        elif command == "toad:clear":
            try:
                line_count = max(0, int(parameters) if parameters.strip() else 0)
            except ValueError:
                self.notify(
                    "Unable to clear—a number was expected",
                    title="/toad:clear",
                    severity="error",
                )
                return True
            if await self.prune_window(line_count, line_count) and not line_count:
                self.call_later(self.window.anchor)
            return True
        elif command == "toad:rename":
            name = parameters.strip()
            if not name:
                self.notify(
                    "Expected a name for the session.\n"
                    'For example: "add comments to blog"',
                    title="/toad:rename",
                    severity="error",
                )
                return True
            if self.agent is not None:
                stored = await self.agent.set_session_name(name)
                self.post_message(messages.SessionUpdate(name=name))
                if not stored:
                    self.notify(
                        "The name could not be stored, so it is not kept",
                        title="/toad:rename",
                        severity="error",
                    )
                    return True
                self.flash(
                    Content.from_markup("Renamed session to [b]'$name'", name=name),
                    style="success",
                )
            return True
        elif command == "toad:session-close":
            self._cancelling = True
            self.prompt.cancel_requests()
            if self.turn == "agent" and self.agent is not None:
                await self.agent.cancel()
            if self.screen.id is not None:
                self.post_message(messages.SessionClose(self.screen.id))
                return True
        elif command == "toad:session-new":
            if self._agent_data is not None:
                self.post_message(
                    messages.SessionNew(
                        self.working_directory,
                        self._agent_data["identity"],
                        parameters.strip(),
                    )
                )
                return True
        elif command == "toad:testimonial":
            if self.agent_title is not None:
                default_testimonial = (
                    f"I'm running {self.agent_title} in the terminal with Toad."
                )
            else:
                default_testimonial = (
                    "Try Toad, the universal interface for AI in your terminal"
                )

            testimonial = parameters or default_testimonial
            from toad.twitter import open_tweet_intent

            open_tweet_intent(
                testimonial,
                url="https://github.com/textualize/toad",
                via="willmcgugan",
                hashtags=["ai"],
            )
            return True

        if command.startswith("toad:"):
            # Never sent to the agent, so a mistyped command is not a prompt
            self.notify(
                f"/{command} is not a Toad command, or is not available here",
                title="Toad command",
                severity="error",
                markup=False,
            )
            return True

        return False
