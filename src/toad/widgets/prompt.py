from __future__ import annotations

from pathlib import Path
import re
from typing import Callable, Literal, Self

from rich.cells import cell_len
from textual import on
from textual.reactive import var, Initialize
from textual.app import ComposeResult

from textual.actions import SkipAction
from textual.binding import Binding

from textual.content import Content
from textual import getters
from textual.message import Message
from textual.widgets import TextArea, Label
from textual import containers
from textual.widget import Widget
from textual.widgets.text_area import Selection
from textual import events

from toad.app import ToadApp
from toad import messages
from toad.widgets.highlighted_textarea import HighlightedTextArea
from toad.widgets.condensed_path import CondensedPath
from toad.widgets.option_picker import OptionPicker
from toad.widgets.path_search import PathSearch
from toad.widgets.plan import Plan
from toad.agent_options import (
    EFFORT_CATEGORY,
    MODE_CATEGORY,
    MODEL_CATEGORY,
    AgentOption,
    find_option,
)
from toad.answer import Answer
from toad.widgets.question import Ask, Question
from toad.widgets.slash_complete import SlashComplete
from toad.messages import UserInputSubmitted
from toad.slash_command import SlashCommand
from toad.prompt.extract import extract_paths_from_prompt
from toad.path_complete import PathComplete

OPTION_INFO = {
    "model-info": MODEL_CATEGORY,
    "effort-info": EFFORT_CATEGORY,
    "mode-info": MODE_CATEGORY,
}
HIDE_SETTINGS = {"AgentInfo": "agent-title", "StatusLine": "status-line"}
MIN_PATH_WIDTH = 12


class InvokeFileSearch(Message):
    pass


class InvokeSlashComplete(Message):
    pass


class AgentInfo(Label):
    pass


class OptionInfo(Label):
    """The current value of one of the agent's options. A click opens the picker."""

    MAX_WIDTH = 24
    option: var[AgentOption | None] = var(None)

    def __init__(self, id: str) -> None:
        super().__init__(id=id, markup=False)

    def watch_option(self, option: AgentOption | None) -> None:
        self.set_class(option is None, "-hidden")
        if option is not None:
            current = option.current_value
            name = current.name
            label = name
            if (
                option.category == MODEL_CATEGORY
                and current.value == "default"
                and any(value.name == current.description for value in option.values)
            ):
                # Claude Code describes its default by the name of another value
                label = current.description
            self.update(Content(label).truncate(self.MAX_WIDTH, ellipsis=True))
            self.tooltip = Content.from_markup(
                "[b]$option[/]: $name\n$description\n\n[dim](click to change)",
                option=option.name,
                name=name,
                description=current.description,
            )

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if self.option is not None:
            self.query_ancestor(Prompt).option_picker.open(self.option.id)


class StatusLine(Label):
    status: var[str | Content] = var("")

    def watch_status(self, status: str) -> None:
        self.set_class(not bool(status), "-hidden")
        self.update(status)
        self.tooltip = status


class PromptContainer(containers.HorizontalGroup):
    def on_mouse_down(self, event: events.MouseUp) -> None:
        for child in self.query("*"):
            if child.has_focus:
                return
        prompt_text_area = self.query_one(PromptTextArea)
        if not prompt_text_area.has_focus:
            prompt_text_area.focus()


class PromptTextArea(HighlightedTextArea):
    HELP = """\
## Prompt

Talk to your agent in natural language.
See on-screen instructions for details.

- Be simple
- Be direct
- Nothing fancy
"""

    BINDING_GROUP_TITLE = "Prompt"

    BINDINGS = [
        Binding(
            "enter",
            "submit",
            "Send",
            key_display="⏎",
            priority=True,
            tooltip="Send the prompt to the agent",
        ),
        # Some terminals send shift+enter as enter. ctrl+j works in all of them.
        Binding(
            "ctrl+j,shift+enter",
            "newline",
            "Line",
            key_display="^j",
            tooltip="Insert a new line (shift+enter also works in some terminals)",
        ),
        Binding(
            "tab",
            "tab_complete",
            "Complete",
            tooltip="Complete path (if possible)",
            priority=True,
            show=False,
        ),
    ]

    app = getters.app(ToadApp)

    auto_completes: var[list[Option]] = var(list)
    multi_line = var(False)
    shell_mode = var(False, bindings=True)
    agent_ready: var[bool] = var(False)
    path_complete: var[PathComplete] = var(Initialize(lambda obj: PathComplete()))
    suggestions: var[list[str] | None] = var(None)
    suggestions_index: var[int] = var(0)

    project_path = var(Path())
    working_directory = var("")

    slash_commands: var[list[SlashCommand]] = var([])
    slash_command_prefixes: var[tuple[str, ...]] = var(())

    class Submitted(Message):
        def __init__(self, markdown: str) -> None:
            self.markdown = markdown
            super().__init__()

    class RequestShellMode(Message):
        pass

    class CancelShell(Message):
        pass

    def watch_slash_commands(self, slash_commands: list[SlashCommand]) -> None:
        """A tuple of slash commands for performance reasons (used with `str.startswith`)."""
        self.slash_command_prefixes = tuple(
            [slash_command.command for slash_command in slash_commands]
        )

    def highlight_slash_command(self, text: str) -> Content:
        """Override slash command highlighting."""

        if text.startswith(self.slash_command_prefixes):
            content = Content(text)
            for slash_command in self.slash_commands:
                if text.startswith(slash_command.command + " "):
                    content = content.stylize(
                        "$text-success", 0, len(slash_command.command)
                    )
                    if (
                        slash_command.hint
                        and len(text) - (len(slash_command.command) + 1) == 0
                    ):
                        content += Content.styled(
                            slash_command.hint, "$text-secondary 70%"
                        )
                    break
            return content
        return Content(text)

    def highlight_shell(self, text: str) -> Content:
        """Override shell highlighting with additional danger detection."""
        content = super().highlight_shell(text)

        if not self.app.settings.get("shell.warn_dangerous", bool):
            return content

        from toad import danger

        spans, _danger_level = danger.detect(
            str(self.project_path), self.working_directory, content.plain
        )
        content = content.add_spans(spans)
        return content

    def on_mount(self) -> None:
        self.highlight_cursor_line = False
        self.hide_suggestion_on_blur = False

    def on_key(self, event: events.Key) -> None:
        if (
            not self.shell_mode
            and self.cursor_location == (0, 0)
            and event.character == "!"
        ):
            self.post_message(self.RequestShellMode())
            event.prevent_default()
        elif self.shell_mode and event.key == "tab":
            event.prevent_default()
        elif event.key not in ("escape", "right"):
            # Right accepts the suggestion, so it must still be there
            self.suggestions = None
            self.suggestion = ""

    def update_suggestion(self) -> None:
        prompt = self.query_ancestor(Prompt)

        if self.selection.start == self.selection.end and self.text.startswith("/"):
            return

        if self.shell_mode and self.cursor_at_end_of_text and "\n" not in self.text:
            if prompt.complete_callback is not None:
                if completes := prompt.complete_callback(self.text):
                    if self.text not in completes:
                        self.suggestion = completes[-1]

    def action_newline(self) -> None:
        self.insert("\n")

    def action_submit(self) -> None:
        if not self.agent_ready and not self.shell_mode:
            self.app.bell()
            self.post_message(
                messages.Flash(
                    "Agent is not ready. Please wait while the agent connects…",
                    "error",
                )
            )
            return
        # Enter runs what is typed. A suggestion is accepted with right or tab.
        self.suggestion = ""
        self.suggestions = None
        if not self.text.strip():
            return
        if not self.shell_mode:
            from toad.widgets.conversation import Conversation

            conversation = self.query_ancestor(Conversation)
            if not conversation.accept_prompt(self.text):
                # One prompt at a time. The draft stays as it is.
                self.app.bell()
                self.post_message(
                    messages.Flash(
                        "The agent is working. Your draft is kept; "
                        "press [b]esc[/b] to stop the turn.",
                        "warning",
                    )
                )
                return
        self.post_message(UserInputSubmitted(self.text, self.shell_mode))
        self.clear()

    def action_cursor_right(self, select: bool = False) -> None:
        if (
            self._has_cursor
            and self.suggestion
            and not select
            and self.cursor_at_end_of_text
        ):
            suggestion = self.suggestion
            if self.suggestions is not None:
                # A path suggestion is one argument, whatever it contains
                suggestion = re.sub(r"([^\w@%+=:,./~-])", r"\\\1", suggestion)
            self.suggestion = ""
            self.suggestions = None
            self.insert(suggestion)
            return
        # The base class would insert the suggestion wherever the cursor is
        self.suggestion = ""
        super().action_cursor_right(select)

    def action_cursor_up(self, select: bool = False):
        if self.selection.is_empty and not select:
            row, _column = self.selection[0]
            if row == 0:
                self.post_message(messages.HistoryMove(-1, self.shell_mode, self.text))
                return
        super().action_cursor_up(select)

    def action_cursor_down(self, select: bool = False):
        if self.selection.is_empty and not select:
            row, _column = self.selection[0]
            if row == (self.wrapped_document.height - 1):
                self.post_message(messages.HistoryMove(+1, self.shell_mode, self.text))
                return
        super().action_cursor_down(select)

    def action_delete_left(self) -> None:
        selection = self.selection
        if selection.start == selection.end and self.selection.end == (0, 0):
            self.post_message(self.CancelShell())
            return
        return super().action_delete_left()

    def action_cursor_line_end(self, select: bool = False) -> None:
        """Move the cursor to the end of the line."""
        if not self._has_cursor:
            self.scroll_end()
            return
        location = self.get_cursor_line_end_location()
        if location == self.cursor_location:
            # If the cursor is already at the end, then we assume the user wants to
            # scroll the conversation to the end
            from toad.widgets.conversation import Conversation

            self.query_ancestor(Conversation).window.anchor()
        else:
            self.move_cursor(location, select=select)

    async def action_tab_complete(self) -> None:
        if not self.shell_mode:
            return

        import shlex

        prompt = self.query_ancestor(Prompt)

        if not self.cursor_at_end_of_text:
            return

        if self.suggestion and self.suggestions is None and " " not in self.text:
            # Completing the command itself, from history. After the first
            # word, tab completes paths, and right accepts a history suggestion.
            self.insert(self.suggestion)
            self.suggestion = ""
            return

        _cursor_row, cursor_column = prompt.prompt_text_area.selection.end
        pre_complete = self.text[:cursor_column]
        post_complete = self.text[cursor_column:]
        try:
            shlex_tokens = shlex.split(pre_complete)
        except ValueError:
            # An unclosed quote. There is nothing to complete yet.
            return
        if not shlex_tokens:
            return

        command = shlex_tokens[0]

        exclude_node_type: Literal["file"] | Literal["dir"] | None = None
        if (
            command
            in self.app.settings.get("shell.directory_commands", str).splitlines()
        ):
            exclude_node_type = "file"
        elif command in self.app.settings.get("shell.file_commands", str).splitlines():
            exclude_node_type = "dir"

        tab_complete, suggestions = await self.path_complete(
            Path(prompt.working_directory),
            shlex_tokens[-1],
            exclude_type=exclude_node_type,
        )

        if tab_complete is not None:
            shlex_tokens = shlex_tokens[:-1] + [shlex_tokens[-1] + tab_complete]
            path_component = Path(prompt.working_directory) / shlex_tokens[-1]
            if path_component.is_file():
                spaces = " "
            else:
                spaces = ""

            self.clear()
            self.insert(
                " ".join(token.replace(" ", "\\ ") for token in shlex_tokens)
                + post_complete
                + spaces
            )
            self.suggestions = None
        else:
            if suggestions != self.suggestions:
                self.suggestions = suggestions or None
                self.suggestions_index = 0
                if suggestions:
                    self.suggestion = suggestions[0]
            elif self.suggestions:
                self.suggestions_index = (self.suggestions_index + 1) % len(
                    self.suggestions
                )
                self.suggestion = self.suggestions[self.suggestions_index]

    async def watch_selection(
        self, previous_selection: Selection, selection: Selection
    ) -> None:
        if previous_selection == selection:
            return
        if selection.start == selection.end:
            previous_y, previous_x = previous_selection.end
            y, x = selection.end
            if y == previous_y:
                direction = -1 if x < previous_x else +1
            else:
                direction = 0
            line = self.document.get_line(y)

            if (
                not self.shell_mode
                and y == 0
                and x == 1
                and direction == +1
                and line
                and line[0] == "/"
            ):
                self.post_message(InvokeSlashComplete())
                return

            if y == 0 and line and line[0] == "/" and direction == -1:
                if line in self.slash_command_prefixes:
                    self.selection = Selection((0, 0), (0, len(line)))
                    return

            for _path, start, end in extract_paths_from_prompt(line):
                if x > start and x < end:
                    self.selection = Selection((y, start), (y, end))
                    break
                if direction == -1 and x == end:
                    self.selection = Selection((y, start), (y, end))
                    break

            if x > 0 and x <= len(line) and line[x - 1] == "@":
                remaining_line = line[x + 1 :]
                if not remaining_line or remaining_line[0].isspace():
                    self.post_message(InvokeFileSearch())


class Prompt(containers.VerticalGroup):

    BINDINGS = [
        Binding("escape", "dismiss", "Dismiss", show=False),
        Binding("shift+tab", "focus_request", "Answer request", show=False),
    ]

    PROMPT_NULL = " "
    PROMPT_SHELL = Content.styled("$", "$text-primary")
    PROMPT_AI = Content.styled("❯", "$text-secondary")
    PROMPT_MULTILINE = Content.styled("☰", "$text-secondary")

    prompt_container = getters.query_one("#prompt-container", Widget)
    prompt_text_area = getters.query_one(PromptTextArea)
    prompt_label = getters.query_one("#prompt", Label)
    current_directory = getters.query_one(CondensedPath)
    path_search = getters.query_one(PathSearch)
    slash_complete = getters.query_one(SlashComplete)
    question = getters.query_one(Question)
    option_picker = getters.query_one(OptionPicker)

    slash_commands: var[list[SlashCommand]] = var(list)
    shell_mode = var(False)
    multi_line = var(False)
    show_path_search = var(False, toggle_class="-show-path-search", bindings=True)
    show_slash_complete = var(False, toggle_class="-show-slash-complete", bindings=True)
    project_path = var(Path, init=False)
    working_directory = var("")
    agent_info = var(Content(""))
    _ask: var[Ask | None] = var(None)
    plan: var[list[Plan.Entry]]
    agent_ready: var[bool] = var(False)
    agent_options: var[list[AgentOption]] = var(list)
    status: var[str | Content] = var("")

    app = getters.app(ToadApp)

    def __init__(
        self,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
        complete_callback: Callable[[str], list[str]] | None = None,
    ):
        super().__init__(name=name, id=id, classes=classes, disabled=disabled)
        self.ask_queue: list[Ask] = []
        self.complete_callback = complete_callback
        self._path_refresh_token: int = 0
        self._paths_stale = False
        """Did files change while the path search was open?"""

    @property
    def text(self) -> str:
        return self.prompt_text_area.text

    @text.setter
    def text(self, text: str) -> None:
        self.prompt_text_area.text = text
        self.prompt_text_area.selection = Selection.cursor(
            self.prompt_text_area.get_cursor_line_end_location()
        )

    def watch_agent_options(self, agent_options: list[AgentOption]) -> None:
        for id, category in OPTION_INFO.items():
            info = self.query_one(f"#{id}", OptionInfo)
            info.option = find_option(agent_options, category)
        self.fit_info()

    def fit_info(self) -> None:
        """Drop fields of the info row that do not fit."""
        self.call_after_refresh(self._fit_info)

    def _fit_info(self) -> None:
        if not self.is_attached:
            return

        def width(selector: str) -> int:
            margin = 2
            widget = self.query_one(f"#info-container {selector}", Label)
            # A dropped field is measured, and one that is hidden otherwise is not
            if widget.has_class("-hidden") or self.app.has_class(
                f"-hide-{HIDE_SETTINGS.get(selector)}"
            ):
                return 0
            content = widget.content
            return margin + (
                content.cell_length
                if isinstance(content, Content)
                else cell_len(str(content))
            )

        container = self.query_one("#info-container")
        available = container.size.width
        available -= width("AgentInfo") + width("#mode-info")
        fits = True
        # In the order they are kept
        for selector in ("#model-info", "StatusLine", "#effort-info"):
            needed = width(selector)
            fits = fits and needed <= available
            self.query_one(f"#info-container {selector}").set_class(not fits, "-dropped")
            if fits:
                available -= needed
        container.set_class(not fits or available < MIN_PATH_WIDTH, "-no-path")

    def watch_project_path(self, old_path: Path, new_path: Path) -> None:
        """Invalidate paths when project path changes; refresh only if open."""
        if old_path != new_path and self.is_mounted:
            self.path_search.invalidate()
            self._path_refresh_token += 1
            if self.show_path_search:
                token = self._path_refresh_token
                self.call_later(self._refresh_path_search_if_current, token)

    def _refresh_path_search_if_current(self, token: int) -> None:
        if (
            self.is_mounted
            and self.show_path_search
            and token == self._path_refresh_token
            and not self.path_search.loaded
        ):
            self.path_search.refresh_paths()

    def ask(self, ask: Ask) -> None:
        """Show a request above the text prompt, or queue it behind the one on display.

        Args:
            ask: An `Ask` instance which contains a question and responses.
        """
        self.ask_queue.append(ask)
        self.app.terminal_alert()
        if self._ask is None:
            self._ask = self.ask_queue.pop(0)
        else:
            self._update_request_titles()

    @property
    def request(self) -> Ask | None:
        """The request on display, if it has not been answered."""
        ask = self._ask
        return None if ask is None or ask.answered else ask

    def _update_request_titles(self) -> None:
        ask = self._ask
        if ask is None:
            return
        pending = 1 + len(self.ask_queue)
        question = self.question
        question.border_title = (
            f"Approval request 1 of {pending}" if pending > 1 else "Approval request"
        )
        if question.has_focus:
            question.border_subtitle = "esc back to the prompt"
        elif ask.review is not None:
            question.border_subtitle = "shift+tab review changes"
        else:
            question.border_subtitle = "shift+tab answer"

    @on(events.DescendantFocus, "Question")
    @on(events.DescendantBlur, "Question")
    def on_question_focus_change(self) -> None:
        self.call_after_refresh(self._update_request_titles)

    def action_focus_request(self) -> None:
        """Move to the request on display, or back to the draft.

        A request never takes the keyboard. The user gives it, with this key or
        by moving focus to it. The key is not one used to edit a draft.
        """
        if (ask := self.request) is None:
            raise SkipAction()
        if self.question.has_focus:
            self._focus_draft()
        elif ask.review is not None:
            ask.review(ask)
        else:
            # At once, so the focus cannot arrive after the request has changed
            self.screen.set_focus(self.question)

    @on(events.Click, "Question")
    def on_question_click(self) -> None:
        if (ask := self.request) is not None and ask.review is not None:
            ask.review(ask)

    def answer(self, ask_id: int, answer: Answer | None) -> None:
        """Answer the request on display.

        Args:
            ask_id: Id of the request the answer was given for.
            answer: The answer, or `None` to cancel the request.
        """
        ask = self._ask
        if ask is None or ask.id != ask_id or ask.answered:
            return
        ask.answered = True
        if ask.callback is not None:
            ask.callback(answer)
        self.set_timer(0.3, lambda: self._next_request(ask_id))

    def _focus_draft(self) -> None:
        """Move the keyboard to the draft before anything else can happen.

        `Widget.focus` moves focus later, which would let a key in transit reach
        the next request.
        """
        self.screen.set_focus(self.prompt_text_area)

    def _next_request(self, ask_id: int) -> None:
        """Replace an answered request with the next in the queue."""
        if self._ask is None or self._ask.id != ask_id:
            return
        if self.question.has_focus:
            # The next request does not inherit the keyboard
            self._focus_draft()
        self._ask = self.ask_queue.pop(0) if self.ask_queue else None
        self.app.terminal_alert(False)

    def cancel_request(self, ask_id: int) -> None:
        """Cancel one request, on display or in the queue."""
        for ask in self.ask_queue:
            if ask.id == ask_id:
                self.ask_queue.remove(ask)
                self.app.terminal_alert(False)
                self._settle(ask)
                self._update_request_titles()
                return
        ask = self._ask
        if ask is not None and ask.id == ask_id:
            self._settle(ask)
            self._close_review(ask)
            self._next_request(ask_id)

    def cancel_requests(self) -> None:
        """Cancel every open request, such as when the turn or the agent ends."""
        asks = [ask for ask in (self._ask, *self.ask_queue) if ask is not None]
        self.ask_queue.clear()
        # Every request is settled before any screen is touched
        for ask in asks:
            self.app.terminal_alert(False)
            self._settle(ask)
        if self.question.has_focus:
            self._focus_draft()
        self._ask = None
        for ask in asks:
            self._close_review(ask)

    def _settle(self, ask: Ask) -> None:
        """Cancel a request, if it has no answer yet."""
        if not ask.answered:
            ask.answered = True
            if ask.callback is not None:
                ask.callback(None)

    def _close_review(self, ask: Ask) -> None:
        if (screen := ask.screen) is not None:
            # Closes at once if it is the current screen, or when it next is
            screen.close(None)

    def watch_agent_ready(self, ready: bool) -> None:
        self.set_class(not ready, "-not-ready")
        if ready:
            self.query_one(AgentInfo).update(self.agent_info)
            self.fit_info()

    def watch_agent_info(self, agent_info: Content) -> None:
        if self.agent_ready:
            self.query_one(AgentInfo).update(agent_info)
        else:
            self.query_one(AgentInfo).update("Initializing…")
        self.fit_info()

    def watch_status(self) -> None:
        self.fit_info()

    def on_resize(self) -> None:
        self.fit_info()

    def on_mount(self) -> None:
        # A setting may hide a field
        self.app.settings_changed_signal.subscribe(self, lambda _: self.fit_info())

    def watch_multiline(self) -> None:
        self.update_prompt()

    def watch_shell_mode(self) -> None:
        self.update_prompt()

    def watch_working_directory(self, working_directory: str) -> None:
        if not working_directory:
            return
        out_of_bounds = not Path(working_directory).is_relative_to(self.project_path)
        if out_of_bounds and not self.has_class("-working-directory-out-of-bounds"):
            self.post_message(
                messages.Flash(
                    "You have navigated away from the project directory",
                    style="error",
                    duration=5,
                )
            )
        self.set_class(
            out_of_bounds,
            "-working-directory-out-of-bounds",
        )

    def watch__ask(self, ask: Ask | None) -> None:
        # A request never takes the keyboard. See `action_focus_request`.
        self.set_class(ask is not None, "-mode-ask")
        if ask is not None:
            self.question.update(ask)
            self._update_request_titles()

    def update_prompt(self):
        """Update the prompt according to the current mode."""
        if self.shell_mode:
            self.prompt_label.update(self.PROMPT_SHELL, layout=False)
            self.add_class("-shell-mode")
            self.prompt_text_area.placeholder = Content.from_markup(
                "Enter shell command\t[b]esc[/b] prompt mode"
            ).expand_tabs(8)
            self.prompt_text_area.highlight_language = "shell"
        else:
            self.prompt_label.update(
                self.PROMPT_MULTILINE if self.multi_line else self.PROMPT_AI,
                layout=False,
            )
            self.remove_class("-shell-mode")

            prompt_message = self.app.settings.get("ui.prompt_message", str)
            self.prompt_text_area.placeholder = Content.assemble(
                f"{prompt_message}\t".expandtabs(8),
                ("!", "bold"),
                " shell  ",
                ("/", "bold"),
                " commands  ",
                ("@", "bold"),
                " files",
            )
            self.prompt_text_area.highlight_language = "markdown"

    def focus(self, scroll_visible: bool = True) -> Self:
        self.query(HighlightedTextArea).focus()
        return self

    def append(self, text: str) -> None:
        self.query_one(HighlightedTextArea).insert(
            text, maintain_selection_offset=False
        )

    def watch_show_path_search(self, show: bool) -> None:
        self._path_refresh_token += 1
        self.prompt_text_area.suggestion = ""
        if show:
            if not self.path_search.loaded:
                self.path_search.refresh_paths()
        else:
            self.path_search.cancel_refresh()
            if self._paths_stale:
                self.path_search.invalidate()
            self._paths_stale = False

    def watch_show_slash_complete(self, show: bool) -> None:
        if show:
            self.slash_complete.focus()

    def files_changed(self) -> None:
        """Called when files change, so the next open of the search scans again."""
        if self.show_path_search:
            # A burst of changes would restart an open search over and over
            self._paths_stale = True
        else:
            self.path_search.invalidate()

    def project_directory_updated(self) -> None:
        """Called when there may be new files."""
        self._path_refresh_token += 1
        if self.show_path_search:
            self.path_search.refresh_paths()
        else:
            self.path_search.invalidate()

    @on(PromptTextArea.RequestShellMode)
    def on_request_shell_mode(self, event: PromptTextArea.RequestShellMode):
        self.shell_mode = True
        self.update_prompt()

    @on(TextArea.Changed)
    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        text = event.text_area.text

        self.multi_line = "\n" in text or "```" in text

        self.update_prompt()

    @on(PromptTextArea.CancelShell)
    def on_cancel_shell(self, event: PromptTextArea.CancelShell):
        self.shell_mode = False

    @on(InvokeFileSearch)
    def on_invoke_file_search(self, event: InvokeFileSearch) -> None:
        event.stop()
        if not self.shell_mode:
            self.path_search.reset()
            self.show_path_search = True

    @on(InvokeSlashComplete)
    def on_invoke_slash_complete(self, event: InvokeSlashComplete) -> None:
        event.stop()
        self.show_slash_complete = True

    @on(messages.PromptSuggestion)
    def on_prompt_suggestion(self, event: messages.PromptSuggestion) -> None:
        event.stop()
        self.prompt_text_area.suggestion = event.suggestion

    @on(SlashComplete.Completed)
    def on_slash_complete_completed(self, event: SlashComplete.Completed) -> None:
        self.prompt_text_area.clear()
        self.prompt_text_area.insert(f"{event.command} ")
        self.prompt_text_area.suggestion = ""
        self.focus()

    @on(messages.Dismiss)
    def on_dismiss(self, event: messages.Dismiss) -> None:
        event.stop()
        if event.widget is self.slash_complete and self.show_slash_complete:
            self.show_slash_complete = False
            self.prompt_text_area.suggestion = ""
            self.focus()
        elif event.widget is self.path_search and self.show_path_search:
            self.show_path_search = False
            self.focus()

    @on(messages.InsertPath)
    def on_insert_path(self, event: messages.InsertPath) -> None:
        event.stop()
        if " " in event.path:
            path = f'"{event.path}"'
        else:
            path = event.path
            if (
                self.prompt_text_area.get_text_range(*self.prompt_text_area.selection)
                != " "
            ):
                path += " "
        self.prompt_text_area.insert(path)

    @on(Question.Answer)
    def on_question_answer(self, event: Question.Answer) -> None:
        """Question has been answered."""
        event.stop()
        if event.ask_id is not None:
            self.answer(event.ask_id, event.answer)

    def suggest(self, suggestion: str) -> None:
        if suggestion.startswith(self.text) and self.text != suggestion:
            self.prompt_text_area.suggestion = suggestion[len(self.text) :]

    def compose(self) -> ComposeResult:
        yield PathSearch(self.project_path).data_bind(root=Prompt.project_path)
        yield SlashComplete().data_bind(slash_commands=Prompt.slash_commands)
        yield Question()
        with PromptContainer(id="prompt-container"):
            with containers.HorizontalGroup(id="text-prompt"):
                yield Label(self.PROMPT_AI, id="prompt", markup=False)
                yield PromptTextArea().data_bind(
                    multi_line=Prompt.multi_line,
                    shell_mode=Prompt.shell_mode,
                    agent_ready=Prompt.agent_ready,
                    project_path=Prompt.project_path,
                    working_directory=Prompt.working_directory,
                    slash_commands=Prompt.slash_commands,
                )
        with containers.HorizontalGroup(id="info-container"):
            yield AgentInfo()
            yield OptionInfo("model-info")
            yield OptionInfo("effort-info")
            yield CondensedPath().data_bind(path=Prompt.working_directory)
            yield StatusLine(markup=False).data_bind(status=Prompt.status)
            yield OptionInfo("mode-info")
        # Not in the info row, which may be hidden
        yield OptionPicker().data_bind(agent_options=Prompt.agent_options)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return True

    def action_dismiss(self) -> None:
        if self.question.has_focus:
            # Back to the draft. The request stays open.
            self._focus_draft()
            return
        if self.prompt_text_area.suggestion:
            self.prompt_text_area.suggestion = ""
            return
        if self.shell_mode:
            self.shell_mode = False
        elif self.show_slash_complete:
            self.show_slash_complete = False
        else:
            raise SkipAction()
