"""Stability faults, each reproduced in its own process.

A case is an expected failure until its fault is fixed. Only `KnownFault` counts as
the expected failure, so a case that breaks in some other way fails the test.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

import pytest

from toad import crash_report, paths

# Faults by case, with the name of the error for crashes
CRASHES = {
    "agent_fail_markup": "MarkupError",
    "rename_markup": "MarkupError",
    "late_session_update": "KeyError",
    "permission_dropped": "InvalidStateError",
    "unlisted_mode": "KeyError",
    "command_without_description": "KeyError",
    "tab_open_quote": "ValueError",
    "no_options": "IndexError",
    "damaged_history": "JSONDecodeError",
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

TIMEOUT = 60


class KnownFault(Exception):
    """A case confirmed its fault."""


def run_case(name: str, directory: Path) -> dict[str, str]:
    """Run a case, and get its outcome."""
    with subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("stability_cases.py")),
            name,
            str(directory),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            output = b""
        finally:
            # Agents and shells the case started
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    lines = output.decode("utf-8", "replace").strip().splitlines()
    if not lines:
        return {"outcome": "hang", "detail": ""}
    return json.loads(lines[-1])


@pytest.mark.parametrize("name", [*CRASHES, *FAULTS])
@pytest.mark.xfail(raises=KnownFault, strict=True)
def test_fault(name: str, tmp_path: Path) -> None:
    result = run_case(name, tmp_path)
    if name in CRASHES:
        known = {"outcome": "crash", "detail": CRASHES[name]}
        if result == known:
            raise KnownFault(name)
    elif result["outcome"] == "fault":
        raise KnownFault(result["detail"])
    assert result["outcome"] == "ok", result


def test_crash_report_has_no_session_text() -> None:
    marker = "private-agent-text"

    def fail(text: str) -> None:
        local = text
        try:
            raise KeyError(local)
        except KeyError as error:
            raise ValueError(f"bad {local}") from error

    try:
        fail(marker)
    except ValueError as error:
        path = crash_report.write(error)

    assert path is not None and path.parent == paths.get_state() / "crashes"
    report = path.read_text("utf-8")
    assert marker not in report
    assert "builtins.KeyError" in report and "builtins.ValueError" in report
    assert "test_stability.py" in report
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_crash_report_failure_is_ignored(monkeypatch) -> None:
    def fail() -> Path:
        raise OSError("read-only")

    monkeypatch.setattr(paths, "get_state", fail)
    assert crash_report.write(ValueError()) is None


def test_crash_writes_report(tmp_path: Path) -> None:
    result = run_case("unhandled_error", tmp_path)
    assert result == {"outcome": "crash", "detail": "ZeroDivisionError"}
    (report,) = (tmp_path / "state" / "toad" / "crashes").glob("*.txt")
    assert "builtins.ZeroDivisionError" in report.read_text("utf-8")
