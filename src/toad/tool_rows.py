"""Text for the rows of tool calls."""

from __future__ import annotations

import difflib
import re
from functools import lru_cache
from pathlib import Path

from rich.text import Text

TAIL_LINES = 3
MAX_TAIL_CHARACTERS = 8192


def relative_title(title: str, project_path: Path | str) -> str:
    """Make the paths in a title relative to the project.

    Args:
        title: Title of a tool call.
        project_path: Path to the project.
    """
    prefix = str(project_path).rstrip("/") + "/"
    if prefix == "/":
        return title
    # The whole path, and not the end of a longer one
    return re.sub(rf"(?<![^\s\"'`(\[=:,]){re.escape(prefix)}(?=[^\s\"'`/])", "", title)


@lru_cache(maxsize=256)
def diff_counts(old_text: str, new_text: str) -> tuple[int, int]:
    """Count the lines that a diff adds and removes."""
    old_lines, new_lines = old_text.splitlines(), new_text.splitlines()
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        lambda line: line in {" ", "\t"}, old_lines, new_lines
    ).get_opcodes():
        if tag != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def output_lines(text: str) -> list[str]:
    """Split the output of a command, as plain lines with none that are blank at the end.

    Args:
        text: Output, which an agent may put in a code fence.
    """
    lines = text.strip("\r\n").splitlines()
    if len(lines) > 1 and lines[0].startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    return lines


def tail(lines: list[str]) -> list[str]:
    """The last lines of output that are not blank, in plain text."""
    plain: list[str] = []
    for line in reversed(lines):
        # The text that a progress bar wrote last
        line = line.rstrip("\r").rpartition("\r")[2][:MAX_TAIL_CHARACTERS]
        line = Text.from_ansi(line).plain.expandtabs(4).rstrip()
        if line:
            plain.append(line)
        if len(plain) == TAIL_LINES:
            break
    return plain[::-1]


def format_duration(seconds: float) -> str:
    """Format a duration, such as `1m 05s`."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes:02}m {seconds:02}s"
    return f"{minutes}m {seconds:02}s" if minutes else f"{seconds}s"
