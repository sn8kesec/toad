"""Log files, written in a thread so that a slow disk can not stall the app."""

from __future__ import annotations

import atexit
from contextlib import suppress
from datetime import datetime
import os
from pathlib import Path
from queue import SimpleQueue
import re
import threading
from time import time
import weakref

MAX_PENDING = 1000
"""Lines waiting to be written. More are dropped, and counted."""
MAX_PENDING_SIZE = 32 * 1024 * 1024
"""Characters waiting to be written, with the same limit. One line is always taken."""
MAX_BYTES = 10 * 1024 * 1024
"""Size at which a log is moved aside. One older part is kept."""
RETENTION_DAYS = 14
EXIT_TIMEOUT_SECONDS = 1.0

_RE_ACCOUNT_FIELD = re.compile(
    r'"(email|organization|organization(?:Id|Name|Uuid)|account(?:Id|Name|Uuid))"'
    r'\s*:\s*"(?:[^"\\]|\\.)*"'
)

_RE_LOG_NAME = re.compile(
    r"_\d{4}-\d\d-\d\dT\d\d_\d\d_\d\d(?:_\d{6})?\.txt(?:\.1)?$"
)
"""Matches the end of a name from `generate_datetime_filename`."""

_writers: weakref.WeakSet[LogWriter] = weakref.WeakSet()


def redact(line: str) -> str:
    """Remove the values of fields that identify the user's account."""
    return _RE_ACCOUNT_FIELD.sub(r'"\1":"[redacted]"', line)


def remove_old_logs(directory: Path) -> None:
    """Remove logs that were last written more than `RETENTION_DAYS` ago.

    Args:
        directory: Toad's log directory. Only files with the names of logs are removed.
    """
    oldest = time() - RETENTION_DAYS * 24 * 60 * 60
    with suppress(OSError):
        for path in directory.iterdir():
            if _RE_LOG_NAME.search(path.name):
                with suppress(OSError):
                    if path.lstat().st_mtime < oldest:
                        path.unlink()


class LogWriter:
    """Writes lines to a file that only the user can read.

    The thread starts with the first line, and ends when the log is closed.
    """

    def __init__(self, path: Path, rotate: bool = True) -> None:
        """
        Args:
            path: Path to the log. Only one writer may use it.
            rotate: Limit the size? The older part replaces any file of that name,
                so the directory must be Toad's own.
        """
        self.path = path
        self._rotate = rotate
        self._queue: SimpleQueue[str | None] = SimpleQueue()
        self._lock = threading.Lock()
        self._pending = 0
        self._pending_size = 0
        self._dropped = 0
        self._closed = False
        self._thread: threading.Thread | None = None

    def write(self, line: str) -> None:
        """Add a line. Returns at once, from any thread.

        Args:
            line: Text to write.
        """
        line = line.rstrip()
        with self._lock:
            if self._closed:
                return
            if self._pending and (
                self._pending >= MAX_PENDING
                or self._pending_size + len(line) > MAX_PENDING_SIZE
            ):
                self._dropped += 1
                return
            self._put_dropped()
            self._put(line)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="log-writer", daemon=True
                )
                self._thread.start()
                _writers.add(self)

    def _put(self, line: str) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        line = f"{timestamp} {line}"
        self._pending += 1
        self._pending_size += len(line)
        self._queue.put(line)

    def _put_dropped(self) -> None:
        if self._dropped:
            self._put(f"[log] {self._dropped} lines dropped")
            self._dropped = 0

    def close(self) -> None:
        """Write the lines that are waiting, then end the thread. Does not wait."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._put_dropped()
            self._queue.put(None)

    def join(self, timeout: float | None = None) -> None:
        """Wait for a closed log to be written."""
        if (thread := self._thread) is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while (line := self._queue.get()) is not None:
            try:
                self._write(redact(line))
            except Exception:
                # The next line may be written
                pass
            with self._lock:
                self._pending -= 1
                self._pending_size -= len(line)

    def _write(self, line: str) -> None:
        with suppress(FileNotFoundError):
            size = self.path.stat().st_size
            # A log from an earlier version may be readable by others
            with suppress(OSError):
                self.path.chmod(0o600)
            if self._rotate and size >= MAX_BYTES:
                self.path.replace(self.path.with_name(f"{self.path.name}.1"))
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with open(descriptor, "a", encoding="utf-8", errors="replace") as log_file:
            log_file.write(f"{line}\n")


@atexit.register
def _close_all() -> None:
    """Give open logs a moment to be written when the app exits."""
    writers = list(_writers)
    for writer in writers:
        writer.close()
    deadline = time() + EXIT_TIMEOUT_SECONDS
    for writer in writers:
        writer.join(max(0.0, deadline - time()))
