import asyncio
from pathlib import Path
from typing import Any, Callable

from textual import work, on
from textual.app import ComposeResult
from textual import containers

from textual import getters
from textual.binding import Binding
from textual.content import Content
from textual.reactive import var, Initialize

from textual.widgets import OptionList, Footer, Static, Select
from textual.widgets.option_list import Option

from toad.answer import Answer
from toad.widgets.question import Question

from toad.app import ToadApp
from toad.display_path import get_display_path, visible
from toad.screens.base import ToadScreen

SOURCE1 = '''\
def loop_first(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first value."""
    iter_values = iter(values)
    try:
        value = next(iter_values)
    except StopIteration:
        return
    yield True, value
    for value in iter_values:
        yield False, value


def loop_first_last(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first and last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)
    except StopIteration:
        return
    first = True
    for value in iter_values:
        yield first, False, previous_value
        first = False
        previous_value = value
    yield first, True, previous_value

'''

SOURCE2 = '''\
def loop_first(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first value.
    
    Args:
        values: iterables of values.

    Returns:
        Iterable of a boolean to indicate first value, and a value from the iterable.
    """
    iter_values = iter(values)
    try:
        value = next(iter_values)
    except StopIteration:
        return
    yield True, value
    for value in iter_values:
        yield False, value


def loop_last(values: Iterable[T]) -> Iterable[tuple[bool, bool, T]]:
    """Iterate and generate a tuple with a flag for last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)
    except StopIteration:
        return
    for value in iter_values:
        yield False, previous_value
        previous_value = value
    yield True, previous_value


def loop_first_last(values: Iterable[ValueType]) -> Iterable[tuple[bool, bool, ValueType]]:
    """Iterate and generate a tuple with a flag for first and last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)  # Get previous value
    except StopIteration:
        return
    first = True

'''


class PermissionsQuestion(Question):
    BINDING_GROUP_TITLE = "Permissions Options"


class ChangesOptionList(OptionList):
    BINDING_GROUP_TITLE = "Changes list"


class DiffViewSelect(Select):
    BINDING_GROUP_TITLE = "Diff view select"


class ToolScroll(containers.VerticalScroll):
    BINDING_GROUP_TITLE = "Changes window"


class PermissionsScreen(ToadScreen[Answer | None]):
    BINDING_GROUP_TITLE = "Permissions"
    AUTO_FOCUS = "Question"
    CSS_PATH = "permissions.tcss"

    TAB_GROUP = Binding.Group("Focus")
    NAVIGATION_GROUP = Binding.Group("Navigation", compact=True)
    ALLOW_GROUP = Binding.Group("Allow once/always", compact=True)
    REJECT_GROUP = Binding.Group("Reject once/always", compact=True)
    BINDINGS = [
        Binding("escape", "later", "Decide later"),
        Binding("j", "next", "Next", group=NAVIGATION_GROUP),
        Binding("k", "previous", "Previous", group=NAVIGATION_GROUP),
        Binding(
            "tab",
            "app.focus_next",
            "Focus next",
            group=TAB_GROUP,
            show=True,
            priority=True,
        ),
        Binding(
            "shift+tab",
            "app.focus_previous",
            "Focus previous",
            group=TAB_GROUP,
            show=True,
            priority=True,
        ),
        Binding(
            "a",
            "select_kind(('allow_once', 'allow'))",
            "Allow once",
            group=ALLOW_GROUP,
            priority=True,
        ),
        Binding(
            "A",
            "select_kind('allow_always')",
            "Allow always",
            group=ALLOW_GROUP,
            priority=True,
        ),
        Binding(
            "r",
            "select_kind(('reject_once', 'reject'))",
            "Reject once",
            group=REJECT_GROUP,
            priority=True,
        ),
        Binding(
            "R",
            "select_kind('reject_always')",
            "Reject always",
            group=REJECT_GROUP,
            priority=True,
        ),
    ]

    tool_container = getters.query_one("#tool-container", containers.VerticalScroll)
    navigator = getters.query_one("#navigator", OptionList)
    question = getters.query_one(PermissionsQuestion)
    index: var[int] = var(0)
    ready: var[bool] = var(False, bindings=True)
    """Have all the changes been shown? No answer is accepted before then."""

    def __init__(
        self,
        options: list[Answer],
        diffs: list[tuple[str, str, str | None, str]] | None = None,
        agent_name: str = "The Agent",
        *,
        project_path: Path | None = None,
        outside: bool = False,
        on_answer: Callable[[Answer], Any] | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ):
        """

        Args:
            options: Potential answers to the permission request.
            diffs: List of diffs to display, tuples of (PATH1, PATH2, SOURCE1, SOURCE2)
            agent_name: Name of the agent.
            project_path: Project directory, used to show relative paths.
            outside: Are the paths resolved, and outside of the project?
            on_answer: Called with the answer as soon as it is given, which may be
                before the screen can close.
            name: Textual name attribute.
            id: Textual id attribute.
            classe: Textual classes.
        """
        super().__init__(name=name, id=id, classes=classes)
        self.options = options
        self.diffs = diffs
        self.agent_name = agent_name
        self.project_path = project_path
        self.outside = outside
        self.on_answer = on_answer
        self._close_requested = False
        self._close_result: Answer | None = None

    def get_diff_type(self) -> str:
        app = self.app
        diff_type = "auto"
        if isinstance(app, ToadApp):
            diff_type = app.settings.get("diff.view", str)
        return diff_type

    diff_type: var[str] = var(Initialize(get_diff_type))

    def compose(self) -> ComposeResult:
        with containers.Grid(classes="top"):
            yield DiffViewSelect(
                [
                    ("Unified diff", "unified"),
                    ("Split diff", "split"),
                    ("Auto diff", "auto"),
                ],
                value=self.diff_type,
                allow_blank=False,
                id="diff-select",
            )
            yield Static(
                Content.from_markup(
                    "[b]Approval request[/b] $name wishes to make the following changes",
                    name=self.agent_name,
                ),
                id="instructions",
            )
            with containers.Vertical(id="nav-container"):
                yield PermissionsQuestion("", options=self.options, disabled=True)
                yield ChangesOptionList(id="navigator")
            yield ToolScroll(id="tool-container")

        yield Footer()

    def action_select_kind(self, kind: str | tuple[str]) -> None:
        self.question.action_select_kind(kind)

    def action_later(self) -> None:
        """Close without an answer. The request stays open."""
        self.close(None)

    def close(self, result: Answer | None) -> None:
        """Close the screen now if it is the current screen, or when it next is.

        Another screen may cover this one, or its session may be in the background.
        Dismissing it then would close the wrong screen.
        """
        if not self._close_requested:
            self._close_requested = True
            self._close_result = result
        if self.is_attached and self._is_top:
            self.dismiss(self._close_result)

    @property
    def _is_top(self) -> bool:
        """Is this the screen that a dismiss would close?"""
        from textual.app import ScreenStackError

        try:
            return self.app.screen is self
        except ScreenStackError:
            return False

    def _on_screen_resume(self, event) -> None:
        super()._on_screen_resume(event)
        if self._close_requested:
            self.call_later(self.close, self._close_result)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "select_kind":
            if not self.ready:
                return False
            kinds = {
                answer.kind
                for answer in self.question.options
                if answer.kind is not None
            }
            check_kinds = set()
            for parameter in parameters:
                if isinstance(parameter, str):
                    check_kinds.add(parameter)
                elif isinstance(parameter, tuple):
                    check_kinds.update(parameter)

            return any(kind in kinds for kind in check_kinds)

        return True

    async def on_mount(self):
        app = self.app
        if isinstance(app, ToadApp):
            diff_view_setting = app.settings.get("diff.view", str)
            self.query_one("#diff-select", Select).value = diff_view_setting
        self.navigator.highlighted = 0

        self._add_diffs()

    @work
    async def _add_diffs(self) -> None:
        """Add any diffs given in the constructor, then accept an answer."""
        diffs = (self.diffs or [])[:]
        self.diffs = None
        for diff in diffs:
            await self.add_diff(*diff)
        self.ready = True
        self.question.disabled = False
        self.question.focus()

    async def add_diff(
        self, path1: str, path2: str, before: str | None, after: str
    ) -> None:
        self.index += 1
        option_id = f"item-{self.index}"
        from toad.widgets.diff_view import make_diff

        if self.outside:
            # Shown as checked. A directory may have changed since.
            path, outside = path2, True
        else:
            path, outside = get_display_path(path2, self.project_path)
        diff_view = make_diff(
            path, path, before, after, id=option_id, outside=outside
        )
        await diff_view.prepare()

        await self.tool_container.mount(diff_view)

        label = Content(visible(path))
        if outside:
            label = Content.assemble(
                label, "\n", ("outside project", "bold $text-warning")
            )
        self.navigator.add_option(Option(label, option_id))

    @on(OptionList.OptionHighlighted)
    def on_option_highlighted(self, event: OptionList.OptionHighlighted):
        self.tool_container.query_one(f"#{event.option_id}").scroll_visible(top=True)

    @on(Question.Answer)
    def on_question_answer(self, event: Question.Answer) -> None:
        if not self.ready or self._close_requested:
            return
        # The answer counts from now, wherever the user goes next
        if self.on_answer is not None:
            self.on_answer(event.answer)
        self.set_timer(0.4, lambda: self.close(event.answer))

    @on(Select.Changed, "#diff-select")
    def on_diff_select(self, event: Select.Changed) -> None:
        diff_type = event.value
        from textual_diff_view import DiffView

        for diff_view in self.query(DiffView):
            diff_view.auto_split = diff_type == "auto"
            diff_view.split = diff_type == "split"

    def action_next(self) -> None:
        self.navigator.action_cursor_down()

    def action_previous(self) -> None:
        self.navigator.action_cursor_up()


class ReviewScreen(ToadScreen[None]):
    """The changes that an agent made, which may only be read."""

    BINDING_GROUP_TITLE = "Review"
    AUTO_FOCUS = "#navigator"
    CSS_PATH = "permissions.tcss"
    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("j", "next", "Next", show=False),
        Binding("k", "previous", "Previous", show=False),
    ]

    tool_container = getters.query_one("#tool-container", containers.VerticalScroll)
    navigator = getters.query_one("#navigator", OptionList)

    def __init__(
        self,
        diffs: list[tuple[str, str | None, str]],
        title: str,
        *,
        project_path: Path | None = None,
        working_tree: bool = False,
    ) -> None:
        """

        Args:
            diffs: The path, text before or `None` for a new file, and text after.
            title: Says what the changes are.
            project_path: Project directory, used to show relative paths.
            working_tree: Also list the changes in the working tree of the git
                repository of the project?
        """
        super().__init__()
        self.diffs = diffs
        self.review_title = title
        self.project_path = project_path
        self.working_tree = working_tree
        self._count = 0

    def compose(self) -> ComposeResult:
        with containers.Grid(classes="top"):
            yield DiffViewSelect(
                [
                    ("Unified diff", "unified"),
                    ("Split diff", "split"),
                    ("Auto diff", "auto"),
                ],
                value=self.app.settings.get("diff.view", str)
                if isinstance(self.app, ToadApp)
                else "auto",
                allow_blank=False,
                id="diff-select",
            )
            yield Static(
                Content.assemble(("Review", "bold"), " ", self.review_title),
                id="instructions",
            )
            with containers.Vertical(id="nav-container"):
                yield ChangesOptionList(id="navigator")
            yield ToolScroll(id="tool-container")
        yield Footer()

    def on_mount(self) -> None:
        self._add_diffs()

    @work
    async def _add_diffs(self) -> None:
        """Add the diffs one at a time, so the screen is used while they are made."""
        from toad.working_tree import read_working_tree

        if self.working_tree:
            self._add_heading("This turn")
        for path, before, after in self.diffs:
            await self._add_diff(path, before, after)
        if self.working_tree:
            if not self.diffs:
                self._add_heading("No changes", muted=True)
            tree = None
            if self.project_path is not None:
                tree = await asyncio.to_thread(read_working_tree, self.project_path)
            if tree is None:
                self._add_heading("Working tree: not a git repository", muted=True)
                return
            # It has work from before the turn, too
            self._add_heading("Working tree (whole repository)")
            if tree.error:
                self._add_heading(tree.error, muted=True)
                return
            for change in tree.changes:
                await self._add_diff(
                    change.path,
                    change.before,
                    change.after,
                    change.note,
                    detail=change.detail,
                    mark_outside=False,
                )
            if not tree.changes:
                self._add_heading("No changes since the last commit", muted=True)
            if tree.more:
                self._add_heading(f"{tree.more} more files", muted=True)

    def _add_heading(self, text: str, muted: bool = False) -> None:
        style = "$text-muted" if muted else "bold $text-secondary"
        self.navigator.add_option(Option(Content.styled(text, style), disabled=True))

    async def _add_diff(
        self,
        path: str,
        before: str | None,
        after: str,
        note: str = "",
        *,
        detail: str = "",
        mark_outside: bool = True,
    ) -> None:
        from toad.widgets.diff_view import make_diff

        option_id = f"item-{self._count}"
        self._count += 1
        shown, outside = get_display_path(path, self.project_path)
        # The whole repository is listed, which may be more than the project
        outside = outside and mark_outside
        if note:
            await self.tool_container.mount(
                Static(Content.assemble((visible(shown), "bold"), "\n", note), id=option_id)
            )
        else:
            diff_view = make_diff(
                shown, shown, before, after, id=option_id, outside=outside
            )
            # The layout chosen while the diffs are added
            layout = self.query_one("#diff-select", Select).value
            diff_view.auto_split = layout == "auto"
            diff_view.split = layout == "split"
            await diff_view.prepare()
            await self.tool_container.mount(diff_view)
        label = Content(visible(shown))
        if outside:
            label = Content.assemble(
                label, "\n", ("outside project", "bold $text-warning")
            )
        if detail or note:
            label = Content.assemble(label, "\n", (detail or note, "$text-muted"))
        self.navigator.add_option(Option(label, option_id))
        if self.navigator.highlighted is None:
            self.navigator.highlighted = self.navigator.option_count - 1

    @on(OptionList.OptionHighlighted)
    def on_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self.tool_container.query_one(f"#{event.option_id}").scroll_visible(top=True)

    @on(Select.Changed, "#diff-select")
    def on_diff_select(self, event: Select.Changed) -> None:
        from textual_diff_view import DiffView

        for diff_view in self.query(DiffView):
            diff_view.auto_split = event.value == "auto"
            diff_view.split = event.value == "split"

    def action_next(self) -> None:
        self.navigator.action_cursor_down()

    def action_previous(self) -> None:
        self.navigator.action_cursor_up()


if __name__ == "__main__":
    SOURCE1 = '''\
def loop_first(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first value."""
    iter_values = iter(values)
    try:
        value = next(iter_values)
    except StopIteration:
        return
    yield True, value
    for value in iter_values:
        yield False, value


def loop_first_last(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first and last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)
    except StopIteration:
        return
    first = True
    for value in iter_values:
        yield first, False, previous_value
        first = False
        previous_value = value
    yield first, True, previous_value

'''

    SOURCE2 = '''\
def loop_first(values: Iterable[T]) -> Iterable[tuple[bool, T]]:
    """Iterate and generate a tuple with a flag for first value.
    
    Args:
        values: iterables of values.

    Returns:
        Iterable of a boolean to indicate first value, and a value from the iterable.
    """
    iter_values = iter(values)
    try:
        value = next(iter_values)
    except StopIteration:
        return
    yield True, value
    for value in iter_values:
        yield False, value


def loop_last(values: Iterable[T]) -> Iterable[tuple[bool, bool, T]]:
    """Iterate and generate a tuple with a flag for last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)
    except StopIteration:
        return
    for value in iter_values:
        yield False, previous_value
        previous_value = value
    yield True, previous_value


def loop_first_last(values: Iterable[ValueType]) -> Iterable[tuple[bool, bool, ValueType]]:
    """Iterate and generate a tuple with a flag for first and last value."""
    iter_values = iter(values)
    try:
        previous_value = next(iter_values)  # Get previous value
    except StopIteration:
        return
    first = True

'''
    from textual import work
    from textual.app import App

    class PermissionTestApp(App):
        @work
        async def on_mount(self) -> None:
            screen = PermissionsScreen(
                [
                    Answer(
                        "Foo, with some long text that should wrap at some point",
                        "allow_once",
                        kind="allow_once",
                    ),
                    Answer("Bar", "bar"),
                ],
                [("foo.py", "foo2.py", SOURCE1, SOURCE2)],
            )
            result = await self.push_screen_wait(screen)
            self.notify(str(result))
            # for repeat in range(5):
            #     await screen.add_diff("foo.py", "foo.py", SOURCE1, SOURCE2)

    app = PermissionTestApp()
    app.run()
