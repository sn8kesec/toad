"""Logs, stall records, and the directory watcher."""

from __future__ import annotations

import asyncio
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path

import pytest
from watchdog.events import FileCreatedEvent, FileMovedEvent

from toad.acp.agent import generate_datetime_filename
from toad import directory_watcher, log_writer, paths, stall_watchdog
from toad.directory_watcher import DirectoryWatcher
from toad.log_writer import LogWriter, redact, remove_old_logs
from toad.stall_watchdog import StallWatchdog, describe

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import drive
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for


def finish(log: LogWriter) -> list[str]:
    log.close()
    log.join(5)
    return log.path.read_text().splitlines()


def test_lines_are_timestamped_and_in_order(tmp_path):
    log = LogWriter(tmp_path / "log.txt")
    for no in range(200):
        log.write(f"[agent] {no}\n")
    lines = finish(log)
    assert [line.split(" ", 1)[1] for line in lines] == [
        f"[agent] {no}" for no in range(200)
    ]
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d ", lines[0])
    log.write("after close")
    assert len(log.path.read_text().splitlines()) == 200


def test_log_is_private(tmp_path):
    path = tmp_path / "log.txt"
    path.write_text("")
    path.chmod(0o644)
    log = LogWriter(path)
    log.write("line")
    finish(log)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_log_rotates(tmp_path, monkeypatch):
    monkeypatch.setattr(log_writer, "MAX_BYTES", 500)
    log = LogWriter(tmp_path / "log.txt")
    for _ in range(50):
        log.write("x" * 40)
    finish(log)
    older = tmp_path / "log.txt.1"
    assert sorted(tmp_path.iterdir()) == [log.path, older]
    assert older.stat().st_size < 700 and log.path.stat().st_size < 700


def test_rotated_log_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(log_writer, "MAX_BYTES", 10)
    path = tmp_path / "log.txt"
    path.write_text("x" * 20)
    path.chmod(0o644)
    log = LogWriter(path)
    log.write("line")
    finish(log)
    older = tmp_path / "log.txt.1"
    assert older.read_text() == "x" * 20
    assert stat.S_IMODE(older.stat().st_mode) == 0o600


def test_log_whose_mode_cannot_change_is_written(tmp_path, monkeypatch):
    def fail(self, mode: int) -> None:
        raise PermissionError

    path = tmp_path / "log.txt"
    path.write_text("")
    monkeypatch.setattr(Path, "chmod", fail)
    log = LogWriter(path)
    log.write("line")
    (line,) = finish(log)
    assert line.endswith(" line")


def test_log_named_by_the_user_replaces_no_other_file(tmp_path, monkeypatch):
    monkeypatch.setattr(log_writer, "MAX_BYTES", 10)
    monkeypatch.setenv("TOAD_LOG", str(tmp_path / "run"))
    (tmp_path / "run.1").write_text("mine")
    agent = make_agent(tmp_path, Target())
    for _ in range(3):
        agent.log("a line over the limit")
    assert len(finish(agent._log_writer)) == 3
    assert (tmp_path / "run.1").read_text() == "mine"


def test_waiting_text_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(log_writer, "MAX_PENDING_SIZE", 1000)
    release = threading.Event()
    write = LogWriter._write

    def slow(self, line: str) -> None:
        release.wait(10)
        write(self, line)

    monkeypatch.setattr(LogWriter, "_write", slow)
    log = LogWriter(tmp_path / "log.txt")
    for size in (2000, 10, 10):
        log.write("x" * size)
    release.set()
    lines = finish(log)
    assert len(lines) == 2
    assert lines[0].endswith("x" * 2000)
    assert re.match(r"\d{4}-.* \[log\] 2 lines dropped$", lines[1])
    assert (log._pending, log._pending_size) == (0, 0)


def test_an_error_does_not_end_the_log(tmp_path, monkeypatch):
    def fail(line: str) -> str:
        if "bad" in line:
            raise MemoryError
        return line

    monkeypatch.setattr(log_writer, "redact", fail)
    log = LogWriter(tmp_path / "log.txt")
    log.write("bad")
    log.write("good")
    (line,) = finish(log)
    assert line.endswith(" good")


def test_slow_disk_does_not_block_and_drops_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(log_writer, "MAX_PENDING", 10)
    release = threading.Event()
    write = LogWriter._write

    def slow(self, line: str) -> None:
        release.wait(10)
        write(self, line)

    monkeypatch.setattr(LogWriter, "_write", slow)
    log = LogWriter(tmp_path / "log.txt")
    start = time.monotonic()
    for no in range(30):
        log.write(str(no))
    assert time.monotonic() - start < 1
    release.set()
    deadline = time.monotonic() + 5
    while log._pending and time.monotonic() < deadline:
        time.sleep(0.01)
    log.write("last")
    lines = finish(log)
    assert len(lines) == 12
    assert lines[-2].endswith("[log] 20 lines dropped")
    assert lines[-1].endswith(" last")


def test_log_that_cannot_be_written_is_ignored(tmp_path):
    log = LogWriter(tmp_path / "missing" / "log.txt")
    log.write("line")
    log.close()
    log.join(5)
    assert not log._thread.is_alive()


def test_account_fields_are_redacted():
    line = '[agent] {"email": "a\\"b@example.com","organization":"Org","text":"email"}'
    assert redact(line) == (
        '[agent] {"email":"[redacted]","organization":"[redacted]","text":"email"}'
    )
    tokens = '{"inputTokens":1,"account":{"plan":"x"}}'
    assert redact(tokens) == tokens


def test_old_logs_are_removed(tmp_path):
    old = time.time() - 15 * 24 * 60 * 60
    logs = [generate_datetime_filename(name, ".txt") for name in ("Claude Code", "new")]
    logs.append(f"{logs[0]}.1")
    directory = tmp_path / generate_datetime_filename("directory", ".txt")
    directory.mkdir()
    for name in (*logs, "notes.txt", "notes.txt.1"):
        (tmp_path / name).write_text("")
    for path in tmp_path.iterdir():
        if path.name != logs[1]:
            os.utime(path, (old, old))
    remove_old_logs(tmp_path)
    remove_old_logs(tmp_path / "missing")
    assert {path.name for path in tmp_path.iterdir()} == {
        logs[1],
        directory.name,
        "notes.txt",
        "notes.txt.1",
    }


def test_stall_is_recorded_with_names_only(tmp_path):
    log = LogWriter(tmp_path / "stalls.txt")
    secret = "the text of a session"

    def stall_here(text: str) -> None:
        time.sleep(1.0)

    async def run() -> None:
        watchdog = StallWatchdog(log)
        watchdog.start()
        await asyncio.sleep(0.3)
        stall_here(secret)
        await asyncio.sleep(0.4)
        # Within the interval, so it is not recorded
        stall_here(secret)
        await asyncio.sleep(0.3)
        watchdog.stop()

    asyncio.run(run())
    lines = finish(log)
    assert len(lines) == 2, lines
    assert "stall_here" in lines[0] and "run" in lines[0]
    assert "[stall] ended after" in lines[1]
    assert secret not in "".join(lines)


def test_responsive_app_records_nothing(tmp_path):
    log = LogWriter(tmp_path / "stalls.txt")

    async def run() -> None:
        watchdog = StallWatchdog(log)
        watchdog.start()
        await asyncio.sleep(0.8)
        watchdog.stop()

    asyncio.run(run())
    log.join(5)
    assert not log.path.exists()


def test_describe_is_bounded():
    def deep(count: int) -> str:
        return describe(sys._getframe()) if not count else deep(count - 1)

    assert deep(50).count(" < ") == stall_watchdog.MAX_FRAMES - 1
    assert describe(None) == ""


def test_app_watches_for_stalls_until_it_exits(project):
    async def steps(pilot) -> None:
        time.sleep(1.0)
        await wait_for(pilot, lambda: any(paths.get_log().glob("stalls_*.txt")))

    drive(make_app(project, mode=None), steps)


class Widget:
    def __init__(self) -> None:
        self.messages: list[float] = []

    def post_message(self, message) -> None:
        self.messages.append(time.monotonic())


@pytest.fixture
def watcher(tmp_path, monkeypatch):
    monkeypatch.setattr(directory_watcher, "DEBOUNCE_SECONDS", 0.1)
    manager = directory_watcher._shared_observer_manager
    monkeypatch.setattr(manager, "register", lambda path, watcher: True)
    monkeypatch.setattr(manager, "unregister", lambda path, watcher: None)
    widget = Widget()
    watcher = DirectoryWatcher(tmp_path, widget)
    # `DirectoryWatcher.start` is replaced for tests
    threading.Thread.start(watcher)
    yield watcher
    watcher.stop()
    watcher.join(5)
    assert not watcher.is_alive()


def test_changes_are_reported_once(watcher, tmp_path):
    for no in range(50):
        watcher.on_any_event(FileCreatedEvent(str(tmp_path / f"{no}.py")))
    time.sleep(0.4)
    assert len(watcher._widget.messages) == 1
    watcher.on_any_event(FileCreatedEvent(str(tmp_path / "later.py")))
    time.sleep(0.4)
    assert len(watcher._widget.messages) == 2


@pytest.mark.parametrize("name", sorted(directory_watcher.IGNORE_NAMES))
def test_changes_in_ignored_directories_are_not_reported(watcher, tmp_path, name):
    path = watcher._path / "package" / name / "file"
    watcher.on_any_event(FileCreatedEvent(str(path)))
    watcher.on_any_event(FileMovedEvent(str(path), f"{path}.new"))
    time.sleep(0.3)
    assert watcher._widget.messages == []
    # A file that leaves the directory is new to the project
    watcher.on_any_event(FileMovedEvent(str(path), str(watcher._path / "file")))
    time.sleep(0.3)
    assert len(watcher._widget.messages) == 1


def test_a_project_inside_an_ignored_name_is_watched(tmp_path):
    project_path = tmp_path / "target" / "project"
    project_path.mkdir(parents=True)
    watcher = DirectoryWatcher(project_path, Widget())
    assert not watcher._is_ignored(str(Path(watcher._path) / "file"))
    assert watcher._is_ignored(str(Path(watcher._path) / ".git" / "index"))
