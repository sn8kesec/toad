"""Files the agent asks Toad to read or write."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import NamedTuple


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

    Args:
        path: Resolved path.
        flags: Flags for `os.open`.

    Raises:
        OSError: If the file can not be opened, or is not a regular file.

    Returns:
        A file descriptor.
    """
    # The path has no symlinks, unless it changed since it was resolved.
    # Opening a FIFO must not wait for the other end.
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags, 0o666)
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


def write_text(path: Path, content: str) -> None:
    """Write text to a resolved path."""
    descriptor = _open(path, os.O_WRONLY | os.O_CREAT)
    with open(descriptor, "w", encoding="utf-8", errors="ignore") as file:
        file.truncate()
        file.write(content)
