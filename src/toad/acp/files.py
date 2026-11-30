"""Files the agent asks Toad to read or write."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import NamedTuple


MAX_PREVIEW_BYTES = 1024 * 1024
DIRECTORY_FLAGS = (
    os.O_DIRECTORY
    | os.O_NOFOLLOW
    # A directory may be searchable without being readable
    | getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY))
)


class ResolvedPath(NamedTuple):
    """A path with symlinks and ".." followed."""

    path: Path
    outside: bool
    """Is the path outside of the project?"""


def resolve_path(project_root: Path, path: str) -> ResolvedPath:
    """Resolve a path from an agent.

    Args:
        project_root: Path to the project.
        path: Path from the agent, which may be relative to the project.

    Raises:
        OSError: If the path can not be resolved.
        ValueError: If the path is not valid.

    Returns:
        The file the path refers to, which may not exist.
    """
    root = project_root.resolve()
    resolved = Path(os.path.realpath(root / path, strict=os.path.ALLOW_MISSING))
    return ResolvedPath(resolved, not resolved.is_relative_to(root))


def _open(path: Path, flags: int) -> int:
    """Open a regular file. The path must be resolved.

    No symlink is followed, so this opens the file that was checked, or fails.

    Args:
        path: Resolved path.
        flags: Flags for `os.open`.

    Raises:
        OSError: If the file can not be opened, or is not a regular file.

    Returns:
        A file descriptor.
    """
    # Opening a FIFO must not wait for the other end
    flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    parent = os.open(path.anchor, DIRECTORY_FLAGS)
    try:
        for name in path.parts[1:-1]:
            child = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(path.name or ".", flags, 0o666, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"Not a regular file: {str(path)!r}")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def read_text(path: Path, errors: str = "ignore") -> str:
    """Read text from a resolved path."""
    with open(_open(path, os.O_RDONLY), encoding="utf-8", errors=errors) as file:
        return file.read()


def read_preview(path: Path) -> str | None:
    """Read text from a resolved path, to show the user what a write replaces.

    Args:
        path: Resolved path.

    Returns:
        Text, or a note if it can not be shown, or `None` if there is no file.
    """
    try:
        with open(_open(path, os.O_RDONLY), "rb") as file:
            data = file.read(MAX_PREVIEW_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        return f"[The existing file can not be shown: {error.strerror or error}]\n"
    if len(data) > MAX_PREVIEW_BYTES:
        return f"[The existing file is larger than {MAX_PREVIEW_BYTES:,} bytes]\n"
    return data.decode("utf-8", "replace")


def write_text(path: Path, content: str) -> None:
    """Write text to a resolved path."""
    descriptor = _open(path, os.O_WRONLY | os.O_CREAT)
    with open(descriptor, "w", encoding="utf-8", errors="ignore") as file:
        file.truncate()
        file.write(content)
