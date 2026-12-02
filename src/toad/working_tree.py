"""The changes in the working tree of a git repository, against its last commit."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

MAX_FILES = 200
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
GIT_TIMEOUT = 10.0
NO_OBJECT = "0" * 40
GITLINK = "160000"


@dataclass(frozen=True)
class TreeChange:
    path: str
    """Absolute path of the file"""
    before: str | None
    """Text in the last commit, or `None` for a file it does not have"""
    after: str
    """Text in the working copy, or of a staged change it hides; empty if deleted"""
    note: str = ""
    """What changed, when there is no diff of text to show"""
    detail: str = ""
    """More about the change, shown with its name"""


@dataclass(frozen=True)
class WorkingTree:
    changes: list[TreeChange]
    more: int = 0
    """Changed files that are not listed"""
    error: str = ""
    """Why the changes could not be read, if they could not"""


class _Git:
    def __init__(self, root: Path) -> None:
        self.root = root

    def run(self, *args: str, input: bytes | None = None) -> bytes | None:
        try:
            result = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(self.root), *args],
                input=input,
                capture_output=True,
                timeout=GIT_TIMEOUT,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    def blobs(self, objects: list[str]) -> dict[str, bytes | None] | None:
        """Read blobs, in one process. A large one is `None`.

        Returns:
            The blobs by name, or `None` if git failed.
        """
        wanted = list(dict.fromkeys(name for name in objects if name != NO_OBJECT))
        if not wanted:
            return {}
        listed = self.run("cat-file", "--batch-check", input="\n".join(wanted).encode() + b"\n")
        if listed is None:
            return None
        sizes: dict[str, int] = {}
        for line in listed.decode("ascii", "replace").splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] == "blob":
                sizes[parts[0]] = int(parts[2])
        small: list[str] = []
        total = 0
        for name in wanted:
            size = sizes.get(name, MAX_FILE_BYTES + 1)
            # What is read in all stays small too
            if size <= MAX_FILE_BYTES and total + size <= MAX_TOTAL_BYTES:
                small.append(name)
                total += size
        found: dict[str, bytes | None] = {name: None for name in wanted}
        if small:
            # Raw blobs, with no conversion of text
            data = self.run("cat-file", "--batch", input="\n".join(small).encode() + b"\n")
            if data is None:
                return None
            offset = 0
            while offset < len(data):
                end = data.index(b"\n", offset)
                name, _, size = data[offset:end].decode("ascii", "replace").split()
                start = end + 1
                found[name] = data[start : start + int(size)]
                offset = start + int(size) + 1
        return found


def _text(data: bytes | None) -> str | None:
    """Decode the text of a file, or `None` if it is binary or large."""
    if data is None or b"\0" in data:
        return None
    return data.decode("utf-8", "replace")


def _read_working(path: Path, root: Path) -> tuple[bytes | None, str]:
    """Read a file of the working tree as git would record it.

    Returns:
        The bytes, or `None` with a note when there is no text to show.
    """
    try:
        # A folder on the way may be a link to outside the repository
        if not Path(os.path.realpath(path.parent)).is_relative_to(root.resolve()):
            return None, "Outside the repository"
        info = path.lstat()
    except FileNotFoundError:
        return b"", "deleted"
    except OSError:
        return None, "Could not be read"
    if stat.S_ISLNK(info.st_mode):
        # Git records where a link points
        return os.fsencode(os.readlink(path)), ""
    if not stat.S_ISREG(info.st_mode):
        return None, "Not a regular file"
    if info.st_size > MAX_FILE_BYTES:
        return None, "Large file"
    try:
        return path.read_bytes(), ""
    except OSError:
        return None, "Could not be read"


def read_working_tree(project_path: Path) -> WorkingTree | None:
    """Read the changes in the repository of a project against its last commit.

    As `git diff HEAD`, the working copy is compared with the last commit, and
    untracked files are listed too. A staged change that the working copy puts
    back is shown as staged. Call it from a
    thread, as it runs git.

    Returns:
        The changes, or `None` if the project is not in a git repository.
    """
    top = _Git(project_path).run("rev-parse", "--show-toplevel")
    if top is None:
        return None
    # Only the end of git's line, as a name may end in a newline
    root = Path(os.fsdecode(top[:-1] if top.endswith(b"\n") else top))
    git = _Git(root)
    status = git.run("status", "--porcelain=v2", "-z", "--untracked-files=all")
    if status is None:
        return WorkingTree([], error="Git could not read the working tree")
    # (path, mode in HEAD, mode in the working tree, object in HEAD, in the index)
    entries: list[tuple[str, str, str, str, str]] = []
    conflicts: set[str] = set()
    fields = iter(status.split(b"\0"))
    for field in fields:
        line = os.fsdecode(field)
        kind = line[:1]
        if kind == "?":
            # The mode in the working tree is not compared for a new file
            entries.append((line[2:], "000000", "100644", NO_OBJECT, NO_OBJECT))
        elif kind in ("1", "2", "u"):
            count = {"1": 8, "2": 9, "u": 10}[kind]
            parts = line.split(" ", count)
            path = parts[count]
            if kind == "u":
                # Stage 2 is this side of the merge, which is HEAD
                mode_head, mode_tree = parts[4], parts[6]
                object_head, object_index = parts[8], NO_OBJECT
            else:
                mode_head, mode_tree = parts[3], parts[5]
                object_head, object_index = parts[6], parts[7]
            if kind == "2":
                # The path it was renamed or copied from comes next
                source = os.fsdecode(next(fields, b""))
                if parts[8].startswith("R") and source:
                    entries.append((source, mode_head, "000000", object_head, NO_OBJECT))
                mode_head, object_head = "000000", NO_OBJECT
            entries.append((path, mode_head, mode_tree, object_head, object_index))
            if kind == "u":
                conflicts.add(path)
    entries = list({entry[0]: entry for entry in entries}.values())
    shown = entries[:MAX_FILES]
    blobs = git.blobs(
        [entry[3] for entry in shown] + [entry[4] for entry in shown]
    )
    if blobs is None:
        return WorkingTree([], error="Git could not read the last commit")
    changes: list[TreeChange] = []
    for path, mode_head, mode_tree, object_head, object_index in shown:
        absolute = str(root / path)
        if GITLINK in (mode_head, mode_tree):
            changes.append(TreeChange(absolute, None, "", note="Submodule changed"))
            continue
        in_head = mode_head != "000000"
        before = _text(blobs.get(object_head)) if in_head else None
        if in_head and before is None:
            changes.append(TreeChange(absolute, None, "", note="Binary or large file"))
            continue
        data, note = _read_working(root / path, root)
        if note == "deleted":
            if before == "":
                changes.append(TreeChange(absolute, None, "", note="Deleted"))
            else:
                changes.append(TreeChange(absolute, before, ""))
            continue
        after = _text(data)
        if after is None:
            changes.append(TreeChange(absolute, None, "", note=note or "Binary file"))
            continue
        detail = "conflict" if path in conflicts else ""
        if after == (before or "") and in_head and object_index not in (NO_OBJECT, object_head):
            # The working copy is as committed, but the index is not
            staged = _text(blobs.get(object_index))
            if staged is None:
                changes.append(TreeChange(absolute, None, "", note="Binary or large file"))
                continue
            after, detail = staged, "staged"
        if after != (before or "") or not in_head:
            changes.append(TreeChange(absolute, before, after, detail=detail))
        elif mode_head != mode_tree and mode_tree != "000000":
            changes.append(
                TreeChange(absolute, None, "", note=f"Mode {mode_head} is now {mode_tree}")
            )
    return WorkingTree(changes, more=max(0, len(entries) - MAX_FILES))
