"""Reports of unhandled errors, kept without any text from the session."""

from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import traceback

from toad import get_version, paths


def _iter_chain(error: BaseException) -> list[BaseException]:
    """Get an error and the errors that led to it, first cause first."""
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        # Textual's WorkerFailed keeps the original error as an attribute
        current = (
            current.__cause__ or current.__context__ or getattr(current, "error", None)
        )
    return chain[::-1]


def render(error: BaseException) -> str:
    """Render a report.

    Messages, source lines, and locals may contain text from an agent or the user,
    so only exception types and code locations are included.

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
    for chained in _iter_chain(error):
        error_type = type(chained)
        lines.append(f"\n{error_type.__module__}.{error_type.__qualname__}")
        for frame, line_no in traceback.walk_tb(chained.__traceback__):
            code = frame.f_code
            lines.append(f"  {code.co_filename}:{line_no} {code.co_qualname}")
    return "\n".join(lines) + "\n"


def write(error: BaseException) -> Path | None:
    """Write a report to the state directory.

    Args:
        error: The unhandled error.

    Returns:
        Path to the report, or `None` if it could not be written.
    """
    try:
        directory = paths.get_state() / "crashes"
        directory.mkdir(0o700, exist_ok=True, parents=True)
        timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S-%f")
        path = directory / f"{timestamp}-{os.getpid()}.txt"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as report_file:
            report_file.write(render(error))
    except Exception:
        # A failure here must not hide the original error
        return None
    return path
