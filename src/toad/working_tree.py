"""The changes in the working tree of a git repository, against its last commit."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

MAX_FILES = 200
MAX_FILE_BYTES = 1024 * 1024
GIT_TIMEOUT = 10.0


@dataclass(frozen=True)
class TreeChange:
    path: str
    """Absolute path of the file"""
    before: str | None
    """Text in the last commit, or `None` for a file it does not have"""
    after: str
    """Text in the working tree, which is empty for a deleted file"""
    note: str = ""
    """Why there is no diff to show, if there is none"""


@dataclass(frozen=True)
class WorkingTree:
    changes: list[TreeChange]
    more: int = 0
    """Changed files that are not listed"""


def _git(root: Path, *args: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _text(data: bytes | None) -> str | None:
    """Decode the text of a file, or `None` if it is binary or large."""
    if data is None or len(data) > MAX_FILE_BYTES or b"\0" in data:
        return None
    return data.decode("utf-8", "replace")


def _read(path: Path) -> bytes | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return b"\0"
        return path.read_bytes()
    except OSError:
        return None


def read_working_tree(project_path: Path) -> WorkingTree | None:
    """Read what changed in the repository of a project since its last commit.

    Staged and unstaged changes and untracked files are listed. Call it from a
    thread, as it runs git.

    Returns:
        The changes, or `None` if the project is not in a git repository.
    """
    top = _git(project_path, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    root = Path(top.decode("utf-8", "replace").strip())
    has_head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD") is not None
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status is None:
        return None
    paths: list[str] = []
    entries = iter(status.decode("utf-8", "surrogateescape").split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            # The path it came from is next. It changed too if it was renamed.
            source = next(entries, "")
            if "R" in code and source:
                paths.append(source)
        paths.append(path)
    paths = list(dict.fromkeys(paths))
    changes: list[TreeChange] = []
    for path in paths[:MAX_FILES]:
        before_data = _git(root, "show", f"HEAD:{path}") if has_head else None
        after_data = _read(root / path)
        before = _text(before_data)
        after = "" if after_data is None else _text(after_data)
        absolute = str(root / path)
        if (before_data is not None and before is None) or after is None:
            changes.append(TreeChange(absolute, None, "", note="Binary or large file"))
        elif before != after:
            changes.append(TreeChange(absolute, before, after))
    return WorkingTree(changes, more=max(0, len(paths) - MAX_FILES))
