import os.path
from pathlib import Path
from typing import NamedTuple
import unicodedata

ESCAPED_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp", "Zs"}
"""Controls, invisible formatting, and separators that look like a space."""
ESCAPED_CHARACTERS = {
    # So an escape cannot be confused with a literal backslash
    "\\",
    # Combining grapheme joiner, which is invisible
    "\u034f",
}


def visible(text: str) -> str:
    """Replace characters that could disguise text with their escape sequences.

    Args:
        text: Text from an untrusted source.

    Returns:
        Text that is safe to display, and different for different input.
    """
    return "".join(
        character.encode("unicode_escape").decode("ascii")
        if character in ESCAPED_CHARACTERS
        or (character != " " and unicodedata.category(character) in ESCAPED_CATEGORIES)
        else character
        for character in text
    )


class DisplayPath(NamedTuple):
    """A path to show when asking for approval. Use `visible` to display it."""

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
        return DisplayPath(path, False)
    try:
        root = project_path.resolve()
        # Follow symlinks and "..", as the write will. The file may not exist yet.
        resolved = Path(os.path.realpath(root / path, strict=os.path.ALLOW_MISSING))
    except (OSError, RuntimeError, ValueError):
        return DisplayPath(path, True)
    if resolved.is_relative_to(root):
        return DisplayPath(str(resolved.relative_to(root)), False)
    return DisplayPath(str(resolved), True)
