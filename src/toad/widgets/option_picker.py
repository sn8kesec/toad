from __future__ import annotations

from textual import on
from textual.binding import Binding
from textual.content import Content
from textual.reactive import var
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from toad import messages
from toad.agent_options import AgentOption
from toad.visuals.columns import Columns


class OptionPicker(OptionList):
    """Lists the agent's options, and the values of one of them."""

    BINDING_GROUP_TITLE = "Options"
    BINDINGS = [Binding("escape", "dismiss", "Back")]

    agent_options: var[list[AgentOption]] = var(list)
    option_id: var[str | None] = var(None, init=False)
    """The option whose values are listed, or `None` to list the options."""

    def __init__(self) -> None:
        super().__init__()
        self._opened_from_list = False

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
        self.highlighted = None
        self._update_rows()
        self.focus()

    def watch_agent_options(self) -> None:
        if self.option_id is not None and self.agent_option is None:
            # The agent withdrew the option
            self.option_id = None
            self._opened_from_list = False
            self.highlighted = None
        self._update_rows()

    def on_blur(self) -> None:
        self.option_id = None

    def _update_rows(self) -> None:
        if (agent_option := self.agent_option) is None:
            self._show_options()
        else:
            self._show_values(agent_option)

    def _show_options(self) -> None:
        columns = Columns("auto", "auto", "flex")
        for option in self.agent_options:
            columns.add_row(
                Content.styled(option.name, "bold"),
                Content(option.current_value.name),
                Content.styled(option.description, "dim"),
            )
        highlighted = self.highlighted
        self.set_options(
            Option(row, id=f"option-{index}") for index, row in enumerate(columns)
        )
        if self.agent_options:
            self.highlighted = min(highlighted or 0, len(self.agent_options) - 1)

    def _show_values(self, agent_option: AgentOption) -> None:
        columns = Columns("auto", "auto", "flex")
        for value in agent_option.values:
            columns.add_row(
                (
                    Content.styled("✓", "$text-success")
                    if value.value == agent_option.current
                    else ""
                ),
                Content.styled(value.name, "bold"),
                Content.styled(value.description, "dim"),
            )
        rows: list[Option] = []
        current: int | None = None
        group = ""
        for index, (row, value) in enumerate(zip(columns, agent_option.values)):
            if value.group != group:
                group = value.group
                rows.append(
                    Option(Content.styled(group, "$text-secondary"), disabled=True)
                )
            if value.value == agent_option.current:
                current = len(rows)
            rows.append(Option(row, id=f"value-{index}"))
        self.set_options(rows)
        if current is not None:
            self.highlighted = current
        else:
            self.action_first()

    @on(OptionList.OptionHighlighted)
    def on_row_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        # The screen would suggest the id of the row in the prompt
        event.stop()

    @on(OptionList.OptionSelected)
    def on_row_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        kind, _, index_text = (event.option_id or "").partition("-")
        if not index_text:
            return
        index = int(index_text)
        if kind == "option":
            if index < len(self.agent_options):
                self.option_id = self.agent_options[index].id
                self._update_rows()
            return
        agent_option = self.agent_option
        if agent_option is not None and index < len(agent_option.values):
            value = agent_option.values[index].value
            if value != agent_option.current:
                self.post_message(messages.ChangeOption(agent_option, value))
            self.blur()

    def action_dismiss(self) -> None:
        agent_option = self.agent_option
        if agent_option is not None and self._opened_from_list:
            index = self.agent_options.index(agent_option)
            self.option_id = None
            self._update_rows()
            self.highlighted = index
        else:
            self.blur()
