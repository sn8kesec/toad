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
    """Changes of the calls with diffs that completed in a turn.

    Any call with a diff counts, whatever its kind.
    """

    _calls: dict[str, list[tuple[str, str | None, str]]] = field(default_factory=dict)
    """Diffs of each call, in the order the calls began"""

    def begin(self, call_id: str) -> None:
        """A call was seen, which sets its place in the order."""
        self._calls.setdefault(call_id, [])

    def add(self, call_id: str, tool_call: protocol.ToolCall) -> None:
        """Set the diffs of a call that completed. A later update replaces them.

        Args:
            call_id: ID of the call.
            tool_call: The tool call.
        """
        diffs: list[tuple[str, str | None, str]] = []
        for content in tool_call.get("content", None) or []:
            match content:
                case {"type": "diff", "path": str(path), "newText": str(new_text)}:
                    old_text = content.get("oldText")
                    old_text = old_text if isinstance(old_text, str) else None
                    diffs.append((path, old_text, new_text))
        self._calls[call_id] = diffs

    @property
    def files(self) -> list[FileChange]:
        """Changes by file, from the text before the first edit to the text after the last.

        An edit whose text before is not the text after the edit before it, as when
        an agent sends part of a file, is a change of its own.
        """
        changes: list[FileChange] = []
        last: dict[str, FileChange] = {}
        for diffs in self._calls.values():
            for path, before, after in diffs:
                change = last.get(path)
                if change is not None and (before or "") == change.after:
                    change.after = after
                else:
                    last[path] = change = FileChange(path, before, after)
                    changes.append(change)
        # A file that the turn put back as it was. A new file has no text before.
        return [change for change in changes if change.before != change.after]

    @property
    def file_count(self) -> int:
        """Files that changed. Parts of one file may be changes of their own."""
        return len({change.path for change in self.files})

    @property
    def counts(self) -> tuple[int, int] | None:
        """Lines added and removed, or `None` if that would take long to count."""
        added = removed = 0
        for change in self.files:
            if (counts := diff_counts(change.before or "", change.after)) is None:
                return None
            added += counts[0]
            removed += counts[1]
        return added, removed
