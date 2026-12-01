from __future__ import annotations

from textual import on
from textual.binding import Binding
from textual.content import Content
from textual.reactive import var
from textual.visual import Visual
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from toad import messages
from toad.agent_options import AgentOption, OptionValue
from toad.visuals.columns import Columns


class OptionPicker(OptionList):
    """Lists the agent's options, and the values of one of them."""

    BINDING_GROUP_TITLE = "Options"
    BINDINGS = [Binding("escape", "dismiss", "Back")]

    agent_options: var[list[AgentOption]] = var(list)
    option_id: var[str | None] = var(None, init=False)
    """The option whose values are listed, or `None` to list the options."""

    MAX_NAME_WIDTH = 30

    def __init__(self) -> None:
        super().__init__()
        self._opened_from_list = False
        self._rows: dict[str, tuple[AgentOption, OptionValue | None]] = {}
        """What each row is for, by the id of the row"""
        self._row_count = 0

    @property
    def agent_option(self) -> AgentOption | None:
        """The option whose values are listed."""
        for option in self.agent_options:
            if option.id == self.option_id:
                return option
        return None

    def open(self, option_id: str | None = None) -> None:
        """Show the picker.

        Args:
            option_id: Option to list the values of, or `None` to list the options.
        """
        self._opened_from_list = option_id is None and len(self.agent_options) > 1
        if option_id is None and len(self.agent_options) == 1:
            option_id = self.agent_options[0].id
        self.option_id = option_id
        self._update_rows()
        self.focus()

    def watch_agent_options(self) -> None:
        if self.has_focus and not self.agent_options:
            self.blur()
            return
        # The row the user is on stays highlighted, if it is still there
        row = self._highlighted_row
        if self.option_id is not None and self.agent_option is None:
            # The agent withdrew the option
            self.option_id = None
            self._opened_from_list = False
            row = None
        # An enter on its way is not a choice of the first value.
        # In the list of options it only opens one.
        self._update_rows(row, first=not self.has_focus or self.agent_option is None)

    def on_blur(self) -> None:
        self.option_id = None
        self._update_rows()

    @property
    def _highlighted_row(self) -> tuple[str, str | None] | None:
        """Ids of the option and value at the highlighted row."""
        if self.highlighted is None:
            return None
        row = self._rows.get(self.get_option_at_index(self.highlighted).id or "")
        if row is None:
            return None
        option, value = row
        return option.id, None if value is None else value.value

    def _add_row(
        self, row: Visual, option: AgentOption, value: OptionValue | None = None
    ) -> Option:
        # An id is not used again, so a selection is never of a row that replaced it
        self._row_count += 1
        row_id = f"row-{self._row_count}"
        self._rows[row_id] = (option, value)
        return Option(row, id=row_id)

    def _update_rows(
        self, highlight: tuple[str, str | None] | None = None, first: bool = True
    ) -> None:
        """Update the rows.

        Args:
            highlight: Ids of the option and value to highlight. If there is no
                such row, the current value is highlighted.
            first: Highlight the first row if there is neither?
        """
        self._rows.clear()
        agent_option = self.agent_option
        if agent_option is None:
            rows = self._get_option_rows()
        else:
            rows = self._get_value_rows(agent_option)
        self.set_options(rows)
        indexes: dict[tuple[str, str | None], int] = {}
        for index, row in enumerate(rows):
            if row.id is not None:
                option, value = self._rows[row.id]
                key = option.id, None if value is None else value.value
                indexes.setdefault(key, index)
        current = agent_option and (agent_option.id, agent_option.current)
        for key in (highlight, current):
            if key in indexes:
                self.highlighted = indexes[key]
                return
        if first:
            self.action_first()

    def _get_name(self, name: str, style: str = "") -> Content:
        return Content.styled(name, style).truncate(
            self.MAX_NAME_WIDTH, ellipsis=True
        )

    def _get_option_rows(self) -> list[Option]:
        columns = Columns("auto", "auto", "flex")
        for option in self.agent_options:
            columns.add_row(
                self._get_name(option.name, "bold"),
                self._get_name(option.current_value.name),
                Content.styled(option.description, "dim"),
            )
        return [
            self._add_row(row, option)
            for row, option in zip(columns, self.agent_options)
        ]

    def _get_value_rows(self, agent_option: AgentOption) -> list[Option]:
        columns = Columns("auto", "auto", "flex")
        for value in agent_option.values:
            columns.add_row(
                (
                    Content.styled("✓", "$text-success")
                    if value.value == agent_option.current
                    else ""
                ),
                self._get_name(value.name, "bold"),
                Content.styled(value.description, "dim"),
            )
        rows: list[Option] = []
        group = ""
        for row, value in zip(columns, agent_option.values):
            if value.group != group:
                group = value.group
                rows.append(
                    Option(Content.styled(group, "$text-secondary"), disabled=True)
                )
            rows.append(self._add_row(row, agent_option, value))
        return rows

    @on(OptionList.OptionHighlighted)
    def on_row_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        # The screen would suggest the id of the row in the prompt
        event.stop()

    @on(OptionList.OptionSelected)
    def on_row_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        row = self._rows.get(event.option_id or "")
        if row is None:
            # The rows have changed since the key was pressed
            return
        option, value = row
        if value is None:
            self.option_id = option.id
            self._update_rows()
            return
        if value.value != option.current:
            self.post_message(messages.ChangeOption(option, value.value))
        self.blur()

    def action_dismiss(self) -> None:
        agent_option = self.agent_option
        if agent_option is not None and self._opened_from_list:
            self.option_id = None
            self._update_rows((agent_option.id, None))
        else:
            self.blur()
