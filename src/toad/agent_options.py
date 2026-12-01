"""Options an agent offers for a session, such as its model and mode."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

from toad.single_line import single_line

SESSION_MODE_ID = "session/set_mode"
"""Id of the option made from session modes, which no other option has."""
MODE_CATEGORY = "mode"
MODEL_CATEGORY = "model"
EFFORT_CATEGORY = "thought_level"


@dataclass(frozen=True)
class OptionValue:
    """A value the user may select."""

    value: str
    name: str
    description: str = ""
    group: str = ""


@dataclass(frozen=True)
class AgentOption:
    """An option, with the values on offer. All text is a single line."""

    id: str
    name: str
    current: str
    values: tuple[OptionValue, ...]
    category: str = ""
    """The category, or the id if the agent left the category out"""
    description: str = ""
    is_session_mode: bool = False
    """Is this the session modes of an agent with no mode option?"""

    @property
    def current_value(self) -> OptionValue:
        """The current value, which the agent may not have listed."""
        for value in self.values:
            if value.value == self.current:
                return value
        return OptionValue(self.current, single_line(self.current))


class OptionError(Exception):
    """An option could not be set. The message is for the user."""


def _text(item: dict, key: str) -> str:
    text = item.get(key)
    return single_line(text) if isinstance(text, str) else ""


def _parse_values(items: object, group: str = "") -> Iterator[OptionValue]:
    """Parse a list of values, or of groups of values."""
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        if isinstance(value := item.get("value"), str):
            yield OptionValue(
                value,
                _text(item, "name") or single_line(value),
                _text(item, "description"),
                group,
            )
        elif not group and isinstance(item.get("options"), list):
            name = _text(item, "name") or _text(item, "group")
            yield from _parse_values(item["options"], name or "Other")


def parse_options(items: object) -> list[AgentOption] | None:
    """Parse the `configOptions` of an agent.

    Args:
        items: Data from the agent.

    Returns:
        Options in the order of the agent, less those which are not a list of values,
            or `None` if the agent gave no list of options.
    """
    if not isinstance(items, list):
        return None
    options: dict[str, AgentOption] = {}
    for item in items:
        match item:
            case {"id": str() as id, "currentValue": str() as current}:
                values = tuple(_parse_values(item.get("options")))
                if (
                    values
                    and item.get("type", "select") == "select"
                    and id != SESSION_MODE_ID
                ):
                    options[id] = AgentOption(
                        id,
                        _text(item, "name") or single_line(id),
                        current,
                        values,
                        _text(item, "category") or id,
                        _text(item, "description"),
                    )
    return list(options.values())


def parse_modes(modes: object) -> AgentOption | None:
    """Make an option from the session modes of an agent.

    Args:
        modes: Data from the agent.

    Returns:
        An option, or `None` if there are no modes.
    """
    match modes:
        case {"currentModeId": str() as current, "availableModes": list() as available}:
            values = tuple(
                OptionValue(
                    mode["id"],
                    _text(mode, "name") or single_line(mode["id"]),
                    _text(mode, "description"),
                )
                for mode in available
                if isinstance(mode, dict) and isinstance(mode.get("id"), str)
            )
            if values:
                return AgentOption(
                    SESSION_MODE_ID,
                    "Mode",
                    current,
                    values,
                    MODE_CATEGORY,
                    is_session_mode=True,
                )
    return None


def has_mode_option(options: Iterable[AgentOption]) -> bool:
    """Do the agent's options have its mode?"""
    return find_option(options, MODE_CATEGORY) is not None


def find_option(options: Iterable[AgentOption], category: str) -> AgentOption | None:
    """Get the first option in a category."""
    for option in options:
        if option.category == category:
            return option
    return None
