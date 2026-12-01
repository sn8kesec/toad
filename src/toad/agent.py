from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from textual.content import Content
from textual.message import Message

from toad.agent_options import AgentOption, OptionError


class AgentReady(Message):
    """Agent is ready."""


@dataclass
class AgentFail(Message):
    """Agent failed to start."""

    message: str
    details: str = ""
    help: str = "fail"


class AgentBase(ABC):
    """Base class for an 'agent'."""

    def __init__(self, project_root: Path) -> None:
        self.project_root_path = project_root
        super().__init__()

    @abstractmethod
    async def send_prompt(self, prompt: str) -> str | None:
        """Send a prompt to the agent.

        Args:
            prompt: Prompt text.

        Returns:
            str: The stop reason.
        """

    async def set_option(self, option: AgentOption, value: str) -> AgentOption:
        """Set the value of an option.

        Args:
            option: One of the agent's options.
            value: One of the option's values.

        Raises:
            OptionError: If the option was not set.

        Returns:
            The option as it is now. The agent may have set another value.
        """
        raise OptionError("This agent has no options")

    async def cancel(self) -> bool:
        """Cancel prompt.

        Returns:
            bool: `True` if success, `False` if the turn wasn't cancelled.

        """
        return False

    async def set_session_name(self, name: str) -> bool:
        """Set the session name.

        Args:
            name: New name for the session.

        Returns:
            `True` if the name was stored, or there is no record to store it in.
        """
        return True

    async def set_session_title(self, title: str) -> bool:
        """Set the session title from the agent.

        Args:
            title: New title, which may be empty.

        Returns:
            `True` if the title was set, or `False` if the user named the session
                or it could not be stored.
        """
        return False

    def get_info(self) -> Content:
        return Content("")

    async def stop(self) -> None:
        """Stop the agent (gracefully exit the process)"""
