"""Reports of unhandled errors, kept without any text from the session."""

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import sys
import sysconfig
import traceback
from types import CodeType

import toad
from toad import get_version, paths


def _iter_chain(error: BaseException) -> list[BaseException]:
    """Get an error and the errors that led to it, first cause first."""
    chain: list[BaseException] = []
    pending: list[object] = [error]
    while pending:
        current = pending.pop()
        if not isinstance(current, BaseException) or any(
            current is seen for seen in chain
        ):
            continue
        chain.append(current)
        # Textual's WorkerFailed keeps the original error as an attribute
        pending.append(getattr(current, "error", None))
        pending.append(current.__cause__ or current.__context__)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return chain[::-1]


def _get_roots() -> list[Path]:
    """Get directories of code that is known not to contain session text."""
    roots = [Path(toad.__file__).parent.parent]
    roots += map(Path, map(sysconfig.get_path, ("purelib", "platlib", "stdlib")))
    return [root.resolve() for root in roots]


def _get_type_name(error: BaseException) -> str:
    """Get the name of an error type, if it was defined by an imported module."""
    error_type = type(error)
    module = sys.modules.get(error_type.__module__)
    if getattr(module, error_type.__name__, None) is not error_type:
        return "(other error)"
    return f"{error_type.__module__}.{error_type.__name__}"


def _get_location(code: CodeType, line_no: int | None, roots: list[Path]) -> str:
    """Get a location relative to a known root, without the user's paths."""
    path = Path(code.co_filename)
    if path.is_absolute() and path.is_file():
        path = path.resolve()
        for root in roots:
            if path.is_relative_to(root):
                # Generated code may have any name, but this file exists
                return f"{path.relative_to(root)}:{line_no}"
    return "(other code)"


def render(error: BaseException) -> str:
    """Render a report.

    Messages, source lines, and locals may contain text from an agent or the user,
    so only exception types, and files and lines of known code, are included.

    Args:
        error: The unhandled error.

    Returns:
        Text of the report.
    """
    lines = [
        f"toad {get_version()}",
        f"python {platform.python_version()} {platform.system()} {platform.machine()}",
        datetime.now(timezone.utc).isoformat(),
    ]
    roots = _get_roots()
    for chained in _iter_chain(error):
        lines.append(f"\n{_get_type_name(chained)}")
        for frame, line_no in traceback.walk_tb(chained.__traceback__):
            lines.append(f"  {_get_location(frame.f_code, line_no, roots)}")
    return "\n".join(lines) + "\n"


def write(error: BaseException) -> Path | None:
    """Write a report to the state directory.

    Args:
        error: The unhandled error.

    Returns:
        Path to the report, or `None` if it could not be written.
    """
    try:
        report = render(error)
        directory = paths.get_state() / "crashes"
        directory.mkdir(0o700, exist_ok=True, parents=True)
        timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S-%f")
        path = directory / f"{timestamp}-{os.getpid()}.txt"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as report_file:
            report_file.write(report)
    except Exception:
        # A failure here must not hide the original error
        return None
    return path
