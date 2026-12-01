"""Records where the app was when it stopped responding."""

from __future__ import annotations

import asyncio
import sys
import threading
from time import monotonic
from types import FrameType

from toad.log_writer import LogWriter

BEAT_SECONDS = 0.1
STALL_SECONDS = 0.5
REPORT_INTERVAL_SECONDS = 10.0
MAX_FRAMES = 12


def describe(frame: FrameType | None) -> str:
    """Get the names of the functions that are running, innermost first.

    Only names of code are included, so the text of a session is not.
    """
    names: list[str] = []
    while frame is not None and len(names) < MAX_FRAMES:
        module = frame.f_globals.get("__name__", "?")
        names.append(f"{module}.{frame.f_code.co_qualname}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(names)


class StallWatchdog:
    """Logs a line when the event loop does not run for `STALL_SECONDS`."""

    def __init__(self, log: LogWriter) -> None:
        self._log = log
        self._stop_event = threading.Event()
        self._last_beat = monotonic()
        self._beat_task: asyncio.Task[None] | None = None
        self._loop_thread_id = 0

    def start(self) -> None:
        """Start watching the running event loop."""
        self._loop_thread_id = threading.get_ident()
        self._last_beat = monotonic()
        self._beat_task = asyncio.create_task(self._beat())
        threading.Thread(target=self._run, name="stall-watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._beat_task is not None:
            self._beat_task.cancel()
        self._log.close()

    async def _beat(self) -> None:
        while True:
            self._last_beat = monotonic()
            await asyncio.sleep(BEAT_SECONDS)

    def _run(self) -> None:
        last_check = monotonic()
        last_report = -REPORT_INTERVAL_SECONDS
        stalled_beat: float | None = None
        while not self._stop_event.wait(BEAT_SECONDS):
            now = monotonic()
            # The whole process may have been suspended
            was_suspended = now - last_check > STALL_SECONDS
            last_check = now
            beat = self._last_beat
            if stalled_beat is not None and beat != stalled_beat:
                self._log.write(f"[stall] ended after {beat - stalled_beat:.1f} s")
                stalled_beat = None
            if (
                stalled_beat is not None
                or was_suspended
                or now - beat < STALL_SECONDS + BEAT_SECONDS
                or now - last_report < REPORT_INTERVAL_SECONDS
            ):
                continue
            stalled_beat = beat
            last_report = now
            # No reference to the frame is kept, as it holds the text of the session
            names = describe(sys._current_frames().get(self._loop_thread_id))
            self._log.write(f"[stall] {names}")
