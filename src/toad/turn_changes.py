"""The changes that the edits of one turn made."""

from __future__ import annotations

from dataclasses import dataclass, field

from toad.acp import protocol
from toad.tool_rows import diff_counts


@dataclass
class FileChange:
    path: str
    before: str | None
    """Text before the first edit, or `None` for a new file"""
    after: str


@dataclass
class TurnChanges:
    """Changes of the edits that completed in a turn, by file."""

    files: dict[str, FileChange] = field(default_factory=dict)

    def add(self, tool_call: protocol.ToolCall) -> None:
        """Add the diffs of a tool call that completed.

        Args:
            tool_call: The tool call.
        """
        for content in tool_call.get("content", None) or []:
            match content:
                case {"type": "diff", "path": str(path), "newText": str(new_text)}:
                    old_text = content.get("oldText")
                    old_text = old_text if isinstance(old_text, str) else None
                    if (change := self.files.get(path)) is None:
                        self.files[path] = FileChange(path, old_text, new_text)
                    else:
                        # From the first text before to the last after
                        change.after = new_text

    @property
    def counts(self) -> tuple[int, int] | None:
        """Lines added and removed, or `None` if that would take long to count."""
        added = removed = 0
        for change in self.files.values():
            if (counts := diff_counts(change.before or "", change.after)) is None:
                return None
            added += counts[0]
            removed += counts[1]
        return added, removed
