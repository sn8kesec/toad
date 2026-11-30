"""Tests for async directory scanning and cancellation."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading

import pytest

from toad import directory
from toad.path_filter import PathFilter


def test_scan_collects_files_directories_and_respects_filter(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.log\nignored_dir\n")
    (tmp_path / "keep.py").write_text("x = 1\n")
    (tmp_path / "skip.log").write_text("log\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "nested.py").write_text("y = 2\n")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "secret.py").write_text("z = 3\n")

    path_filter = PathFilter.from_git_root(tmp_path)

    files_only = asyncio.run(
        directory.scan(tmp_path, path_filter=path_filter, add_directories=False)
    )
    assert set(files_only) == {
        tmp_path / ".gitignore",
        tmp_path / "keep.py",
        tmp_path / "sub" / "nested.py",
    }

    with_dirs = asyncio.run(
        directory.scan(tmp_path, path_filter=path_filter, add_directories=True)
    )
    assert set(with_dirs) == {
        tmp_path / ".gitignore",
        tmp_path / "keep.py",
        tmp_path / "sub",
        tmp_path / "sub" / "nested.py",
    }


def test_scan_cancel_while_to_thread_blocked_stops_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / name / "deep").mkdir(parents=True)
        (tmp_path / name / "deep" / "file.py").write_text("pass\n")

    entered = threading.Event()
    release = threading.Event()
    scanned: list[Path] = []
    finished: list[Path] = []
    original_scan_directory = directory.ScanJob._scan_directory

    def slow_scan(self, root: Path, path_filter: PathFilter | None = None):
        scanned.append(root)
        entered.set()
        release.wait(10)
        result = original_scan_directory(self, root, path_filter)
        finished.append(root)
        return result

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", slow_scan)

    async def run() -> None:
        task = asyncio.create_task(directory.scan(tmp_path))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        done, _ = await asyncio.wait([task], timeout=1.0)
        assert task in done
        assert task.cancelled()
        count_at_cancel = len(scanned)
        release.set()
        await asyncio.sleep(0.1)
        assert len(scanned) == count_at_cancel
        assert len(finished) == count_at_cancel

    asyncio.run(run())


def test_scan_timeout_stops_workers_and_returns_partial_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "root.py").write_text("root = 1\n")
    (tmp_path / "slow").mkdir()
    (tmp_path / "slow" / "deeper").mkdir()
    (tmp_path / "slow" / "deeper" / "leaf.py").write_text("leaf = 1\n")

    slow_entered = threading.Event()
    release = threading.Event()
    scanned: list[Path] = []
    original_scan_directory = directory.ScanJob._scan_directory

    def gated_scan(self, root: Path, path_filter: PathFilter | None = None):
        scanned.append(root)
        if root == tmp_path / "slow":
            slow_entered.set()
            release.wait(10)
        return original_scan_directory(self, root, path_filter)

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", gated_scan)

    async def run() -> None:
        results = await directory.scan(tmp_path, max_duration=1.0)
        assert slow_entered.is_set()
        assert tmp_path / "root.py" in results
        assert tmp_path / "slow" / "deeper" / "leaf.py" not in results
        snapshot = list(results)
        count_after_timeout = len(scanned)
        release.set()
        await asyncio.sleep(0.1)
        assert results == snapshot
        assert len(scanned) == count_after_timeout

    asyncio.run(run())


def test_scan_cancelled_before_start_propagates_cleanly(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n")

    async def run() -> None:
        task = asyncio.create_task(directory.scan(tmp_path))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_scan_job_accounting_when_scan_directory_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "good.py").write_text("ok = 1\n")
    (tmp_path / "bad_dir").mkdir()
    original_scan_directory = directory.ScanJob._scan_directory

    def failing_scan(self, root: Path, path_filter: PathFilter | None = None):
        if root == tmp_path / "bad_dir":
            raise RuntimeError("boom")
        return original_scan_directory(self, root, path_filter)

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", failing_scan)

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(directory.scan(tmp_path, max_duration=1.0))


def test_scan_tolerates_ioerror_and_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "good.py").write_text("ok = 1\n")
    bad_dir = tmp_path / "bad_dir"
    bad_dir.mkdir()
    original_iterdir = Path.iterdir

    def gated_iterdir(self: Path):
        if self == bad_dir:
            raise PermissionError("denied")
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", gated_iterdir)

    results = asyncio.run(directory.scan(tmp_path, max_duration=1.0))
    assert results == [tmp_path / "good.py"]


def test_scan_worker_exception_does_not_deadlock_with_queued_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subdirs = [tmp_path / f"dir_{index}" for index in range(6)]
    for subdir in subdirs:
        subdir.mkdir()
        (subdir / "file.py").write_text("x = 1\n")

    failing_dirs = set(subdirs[:5])
    original_scan_directory = directory.ScanJob._scan_directory

    def failing_scan(self, root: Path, path_filter: PathFilter | None = None):
        if root in failing_dirs:
            raise RuntimeError("worker boom")
        return original_scan_directory(self, root, path_filter)

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", failing_scan)

    async def run_no_timeout() -> None:
        with pytest.raises(RuntimeError, match="worker boom"):
            await asyncio.wait_for(
                directory.scan(tmp_path, max_duration=None),
                timeout=1.0,
            )

    asyncio.run(run_no_timeout())

    blocked_entered = threading.Event()
    release = threading.Event()

    def blocked_and_failing_scan(self, root: Path, path_filter: PathFilter | None = None):
        if root == subdirs[0]:
            blocked_entered.set()
            release.wait(10)
            return [], []
        if root == subdirs[1]:
            blocked_entered.wait(5)
            raise RuntimeError("fast boom")
        return original_scan_directory(self, root, path_filter)

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", blocked_and_failing_scan)

    async def run_with_blocked_sibling() -> None:
        try:
            with pytest.raises(RuntimeError, match="fast boom"):
                await asyncio.wait_for(
                    directory.scan(tmp_path, max_duration=5.0),
                    timeout=1.0,
                )
        finally:
            release.set()

    asyncio.run(run_with_blocked_sibling())


def test_scan_root_exception_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_scan(self, root: Path, path_filter: PathFilter | None = None):
        raise RuntimeError("root boom")

    monkeypatch.setattr(directory.ScanJob, "_scan_directory", failing_scan)

    with pytest.raises(RuntimeError, match="root boom"):
        asyncio.run(directory.scan(tmp_path, max_duration=1.0))


def test_two_directory_suggestions_at_once_do_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from toad.directory_suggester import ListDirCache

    (tmp_path / "sub").mkdir()
    to_thread = asyncio.to_thread

    async def slow_to_thread(function, *args):
        await asyncio.sleep(0.05)
        return await to_thread(function, *args)

    monkeypatch.setattr(asyncio, "to_thread", slow_to_thread)

    async def run() -> None:
        cache = ListDirCache()
        results = await asyncio.gather(
            cache.listdir(tmp_path, 10), cache.listdir(tmp_path, 10)
        )
        assert results == [[tmp_path / "sub"]] * 2

    errors: list[BaseException] = []

    def run_in_thread() -> None:
        try:
            asyncio.run(run())
        except BaseException as error:
            errors.append(error)

    runner = threading.Thread(target=run_in_thread, daemon=True)
    runner.start()
    runner.join(5)
    assert not runner.is_alive(), "the event loop is blocked"
    assert errors == []
