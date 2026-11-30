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
MAX_BYTES = 10 * 1024 * 1024
"""Size at which a log is moved aside. One older part is kept."""
RETENTION_DAYS = 14
EXIT_TIMEOUT_SECONDS = 1.0

_RE_ACCOUNT_FIELD = re.compile(
    r'"(email|organization|organization(?:Id|Name|Uuid)|account(?:Id|Name|Uuid))"'
    r'\s*:\s*"(?:[^"\\]|\\.)*"'
)

_writers: weakref.WeakSet[LogWriter] = weakref.WeakSet()


def redact(line: str) -> str:
    """Remove the values of fields that identify the user's account."""
    return _RE_ACCOUNT_FIELD.sub(r'"\1":"[redacted]"', line)


def remove_old_logs(directory: Path) -> None:
    """Remove logs that were last written more than `RETENTION_DAYS` ago.

    Args:
        directory: Directory that holds only Toad's logs.
    """
    oldest = time() - RETENTION_DAYS * 24 * 60 * 60
    with suppress(OSError):
        for path in directory.iterdir():
            if path.name.endswith((".txt", ".txt.1")):
                with suppress(OSError):
                    if path.lstat().st_mtime < oldest:
                        path.unlink()


class LogWriter:
    """Writes lines to a file that only the user can read.

    The thread starts with the first line, and ends when the log is closed.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._queue: SimpleQueue[str | None] = SimpleQueue()
        self._lock = threading.Lock()
        self._pending = 0
        self._dropped = 0
        self._closed = False
        self._thread: threading.Thread | None = None

    def write(self, line: str) -> None:
        """Add a line. Returns at once, from any thread.

        Args:
            line: Text to write.
        """
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        with self._lock:
            if self._closed:
                return
            if self._pending >= MAX_PENDING:
                self._dropped += 1
                return
            self._pending += 1
            if self._dropped:
                self._queue.put(f"{timestamp} [log] {self._dropped} lines dropped")
                self._pending += 1
                self._dropped = 0
            self._queue.put(f"{timestamp} {line.rstrip()}")
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="log-writer", daemon=True
                )
                self._thread.start()
                _writers.add(self)

    def close(self) -> None:
        """Write the lines that are waiting, then end the thread. Does not wait."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._dropped:
                self._queue.put(f"[log] {self._dropped} lines dropped")
            self._queue.put(None)

    def join(self, timeout: float | None = None) -> None:
        """Wait for a closed log to be written."""
        if (thread := self._thread) is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while (line := self._queue.get()) is not None:
            with suppress(OSError):
                self._write(redact(line))
            with self._lock:
                self._pending -= 1

    def _write(self, line: str) -> None:
        with suppress(FileNotFoundError):
            if self.path.stat().st_size >= MAX_BYTES:
                self.path.replace(self.path.with_name(f"{self.path.name}.1"))
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with open(descriptor, "a", encoding="utf-8", errors="replace") as log_file:
            # A log from before this limit may be readable by others
            with suppress(OSError):
                os.fchmod(descriptor, 0o600)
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
