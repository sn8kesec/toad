"""Stability faults, each reproduced in its own process.

A case is an expected failure until its fault is fixed. Only `KnownFault` counts as
the expected failure, so a case that breaks in some other way fails the test.
"""

from __future__ import annotations

from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from typing import Any

import psutil
import pytest
from textual.app import App

import toad
from toad import crash_report, paths
from toad.app import ToadApp

# Crashes by case, with the error and a function in Toad that it passes through
CRASHES = {
    "agent_fail_markup": ("MarkupError", "on_agent_fail"),
    "rename_markup": ("MarkupError", "slash_command"),
    "late_session_update": ("KeyError", "update_session"),
    "permission_dropped": ("InvalidStateError", "request_permissions"),
    "unlisted_mode": ("KeyError", "on_acp_set_options"),
    "command_without_description": ("KeyError", "on_acp_available_commands_update"),
    "tab_open_quote": ("ValueError", "action_tab_complete"),
    "no_options": ("IndexError", "action_select"),
    "damaged_history": ("JSONDecodeError", "get_entry"),
}
FAULTS = [
    "agent_exit",
    "long_line",
    "duplicate_response",
    "double_enter",
    "shell_start",
    "agent_orphan",
    "typing_answers_permission",
    "follow_after_cursor",
    "prune_moves_reader",
    "update_collapses_tool",
    "prune_running_tool",
    "hidden_diff",
    "scan_at_launch",
    "scan_ignores_cancel",
]

# Cases whose fault is fixed. The rest are expected failures until their fix.
FIXED = {
    "agent_fail_markup",
    "rename_markup",
    "late_session_update",
    "permission_dropped",
    "unlisted_mode",
    "command_without_description",
    "tab_open_quote",
    "no_options",
    "damaged_history",
    "double_enter",
    "typing_answers_permission",
    "follow_after_cursor",
    "prune_moves_reader",
    "update_collapses_tool",
    "prune_running_tool",
    "hidden_diff",
    "agent_exit",
    "long_line",
    "duplicate_response",
    "shell_start",
    "agent_orphan",
    "scan_at_launch",
    "scan_ignores_cancel",
}

TIMEOUT = 60


class KnownFault(Exception):
    """A case confirmed its fault."""


def kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Kill a process, and its descendants in any session."""
    with suppress(psutil.Error):
        for child in psutil.Process(process.pid).children(recursive=True):
            with suppress(psutil.Error):
                child.kill()
    process.kill()


def run_case(name: str, directory: Path) -> dict[str, Any]:
    """Run a case, and get its outcome."""
    case_runner = Path(__file__).with_name("stability_cases.py")
    with (
        (directory / "stderr.txt").open("w+b") as stderr,
        subprocess.Popen(
            [sys.executable, str(case_runner), name, str(directory)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr,
            start_new_session=True,
        ) as process,
    ):
        try:
            output, _ = process.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            kill_tree(process)
            output = b""
        finally:
            # Processes that are no longer descendants
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        stderr.seek(0)
        errors = stderr.read().decode("utf-8", "replace")[-2000:]
    lines = output.decode("utf-8", "replace").strip().splitlines()
    result = json.loads(lines[-1]) if lines else {"outcome": "hang"}
    return {**result, "stderr": errors}


@pytest.mark.parametrize(
    "name",
    [
        (
            name
            if name in FIXED
            else pytest.param(
                name, marks=pytest.mark.xfail(raises=KnownFault, strict=True)
            )
        )
        for name in (*CRASHES, *FAULTS)
    ],
)
def test_fault(name: str, tmp_path: Path) -> None:
    result = run_case(name, tmp_path)
    if name in CRASHES:
        error, function = CRASHES[name]
        if (
            result["outcome"] == "crash"
            and result["detail"] == error
            and function in result["functions"]
        ):
            raise KnownFault(name)
    elif result["outcome"] == "fault":
        raise KnownFault(result["detail"])
    assert result["outcome"] == "ok", result


def test_crash_report_has_no_session_text() -> None:
    marker = "private-agent-text"
    private_type = type(marker, (Exception,), {})
    private_code = compile("def fail(error): raise error", marker, "exec")
    scope: dict[str, Any] = {}
    exec(private_code, scope)
    # A known file does not make the name of the code safe
    scope["fail"].__code__ = scope["fail"].__code__.replace(
        co_filename=crash_report.__file__, co_qualname=marker, co_name=marker
    )

    def fail(text: str) -> None:
        local = text
        try:
            scope["fail"](private_type(local))
        except private_type as error:
            raise ExceptionGroup(local, [KeyError(local), error]) from error

    try:
        fail(marker)
    except ExceptionGroup as error:
        path = crash_report.write(error)

    assert path is not None and path.parent == paths.get_state() / "crashes"
    report = path.read_text("utf-8")
    assert marker not in report
    assert str(Path.home()) not in report
    assert "builtins.KeyError" in report and "builtins.ExceptionGroup" in report
    assert "(other error)" in report and "(other code)" in report
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_crash_report_ignores_other_error_attributes() -> None:
    error = ValueError()
    error.error = "text"
    assert crash_report.write(error) is not None


def test_crash_report_failure_keeps_original_error(monkeypatch) -> None:
    handled: list[Exception] = []
    monkeypatch.setattr(
        App, "_handle_exception", lambda self, error: handled.append(error)
    )
    monkeypatch.delattr(toad, "crash_report")
    monkeypatch.setitem(sys.modules, "toad.crash_report", None)
    error = ValueError()
    ToadApp()._handle_exception(error)
    assert handled == [error]


def test_crash_report_failure_is_ignored(monkeypatch) -> None:
    def fail() -> Path:
        raise OSError("read-only")

    monkeypatch.setattr(paths, "get_state", fail)
    assert crash_report.write(ValueError()) is None


def test_crash_writes_report(tmp_path: Path) -> None:
    result = run_case("unhandled_error", tmp_path)
    assert (result["outcome"], result["detail"]) == ("crash", "ZeroDivisionError")
    (report,) = (tmp_path / "state" / "toad" / "crashes").glob("*.txt")
    assert "builtins.ZeroDivisionError" in report.read_text("utf-8")
