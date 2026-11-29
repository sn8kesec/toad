from pathlib import Path
import re
from typing import NamedTuple

# Control characters, line separators, and marks that change the direction of text
HIDDEN_CHARACTERS = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]"
)


def visible(text: str) -> str:
    """Replace characters that could disguise text with their escape sequences.

    Args:
        text: Text from an untrusted source.

    Returns:
        Text that is safe to display.
    """
    return HIDDEN_CHARACTERS.sub(
        lambda match: match.group().encode("unicode_escape").decode("ascii"), text
    )


class DisplayPath(NamedTuple):
    """A path to show when asking for approval."""

    path: str
    """Path relative to the project, or the full path if it is outside."""
    outside: bool
    """Is the path outside of the project, or impossible to resolve?"""


def get_display_path(path: str, project_path: Path | None) -> DisplayPath:
    """Get the path to show for a file an agent wants to write.

    Args:
        path: Path from the agent, which may be relative to the project.
        project_path: Path to the project, or `None` if there is no project.

    Returns:
        Path to display.
    """
    if project_path is None:
        return DisplayPath(visible(path), False)
    try:
        root = project_path.resolve()
        # Follow symlinks and "..", as the write will
        resolved = (root / path).resolve()
    except (OSError, RuntimeError, ValueError):
        return DisplayPath(visible(path), True)
    if resolved.is_relative_to(root):
        return DisplayPath(visible(str(resolved.relative_to(root))), False)
    return DisplayPath(visible(str(resolved)), True)
