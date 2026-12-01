"""Replay an agent session through a headless app, and report how long the UI stalls.

    uv run python tools/replay.py [LOG] [--runs N] [--delay SECONDS]

LOG is a file from Toad's log directory, with or without timestamps. Logs may contain private code, so do not
commit them. With no LOG, a generated session is used. Runs in a temporary profile
and project.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import perf_counter

TESTS = Path(__file__).resolve().parent.parent / "tests"
sys.path.insert(0, str(TESTS))

BEAT = 0.005
"""Period of the timer that measures stalls."""
BLOCKED = 0.05
"""Delays over this count as blocked time."""


def write_synthetic_log(path: Path) -> None:
    """Write a log of a session that reads and edits large files."""
    source = [f"def function_{no}(value: int) -> int:" for no in range(3000)]
    source = [line for head in source for line in (head, "    return value + 1")]

    def update(**fields) -> str:
        message = {"method": "session/update", "params": {"update": fields}}
        return f"[agent] {json.dumps(message)}\n"

    with path.open("w", encoding="utf-8") as log_file:
        for no in range(40):
            for _ in range(3):
                for kind in ("agent_thought_chunk", "agent_message_chunk"):
                    content = {"type": "text", "text": f"Looking at part {no}.\n\n"}
                    log_file.write(update(sessionUpdate=kind, content=content))
            tool_call = {"toolCallId": f"call-{no}", "title": f"Edit file_{no}.py"}
            log_file.write(
                update(sessionUpdate="tool_call", status="in_progress", **tool_call)
            )
            size = len(source) if no % 10 == 0 else 400
            before = source[:size]
            after = [*before[:10], f"# change {no}", *before[10:]]
            diff = {
                "type": "diff",
                "path": f"file_{no}.py",
                "oldText": "\n".join(before),
                "newText": "\n".join(after),
            }
            for status in ("in_progress", "completed"):
                log_file.write(
                    update(
                        sessionUpdate="tool_call_update",
                        status=status,
                        content=[diff],
                        **tool_call,
                    )
                )


async def replay(directory: Path, log: Path, delay: float) -> dict[str, float]:
    from stability_cases import Harness

    harness = Harness(directory)
    agent = harness.agent(
        {"log": {"path": str(log), "delay": delay}},
        {"response": {"stopReason": "end_turn"}},
    )
    delays: list[float] = []

    async def beat() -> None:
        last = perf_counter()
        while True:
            await asyncio.sleep(BEAT)
            now = perf_counter()
            delays.append(now - last - BEAT)
            last = now

    async with harness.start(agent):
        beat_task = asyncio.create_task(beat())
        conversation = harness.conversation
        assert await harness.wait_for(lambda: conversation.agent_ready)
        await asyncio.sleep(1)
        delays.clear()
        start = perf_counter()
        await harness.prompt()
        assert await harness.wait_for(
            lambda: conversation.turn == "client", timeout=600
        ), "the turn did not end"
        duration = perf_counter() - start
        beat_task.cancel()

    if not delays:
        raise SystemExit("the replay was too short to measure")
    delays.sort()
    blocked = sum(delay for delay in delays if delay > BLOCKED)
    return {
        "turn_s": duration,
        "p95_ms": delays[int(len(delays) * 0.95)] * 1000,
        "p99_ms": delays[int(len(delays) * 0.99)] * 1000,
        "max_ms": delays[-1] * 1000,
        "stalls_over_100ms": sum(delay > 0.1 for delay in delays),
        "blocked_percent": 100 * blocked / duration,
    }


def main() -> None:
    import os

    from stability_cases import stub_side_effects

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("log", nargs="?", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--delay", type=float, default=0.03)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be 1 or more")

    with tempfile.TemporaryDirectory(prefix="toad-replay-") as temporary:
        root = Path(temporary)
        for kind in ("CONFIG", "DATA", "STATE", "CACHE"):
            os.environ[f"XDG_{kind}_HOME"] = str(root / kind.lower())
        stub_side_effects()
        log = args.log
        if log is None:
            log = root / "synthetic.txt"
            write_synthetic_log(log)
        runs = []
        for no in range(args.runs):
            directory = root / f"run-{no}"
            directory.mkdir()
            runs.append(asyncio.run(replay(directory, log.resolve(), args.delay)))

    for name in runs[0]:
        values = [run[name] for run in runs]
        print(
            f"{name:20} median {median(values):9.1f}"
            f"  min {min(values):9.1f}  max {max(values):9.1f}"
        )


if __name__ == "__main__":
    main()
