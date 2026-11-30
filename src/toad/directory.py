from __future__ import annotations

import asyncio
from itertools import filterfalse
from typing import Callable
from time import time
from os import PathLike
from pathlib import Path
import threading

from textual._partition import partition

from toad.path_filter import PathFilter


class ScanJob:
    """A single directory scanning job."""

    def __init__(
        self,
        name: str,
        queue: asyncio.Queue[Path],
        results: list[Path],
        path_filter: PathFilter | None = None,
        add_directories=False,
        cancel_event: threading.Event | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        self.queue = queue
        self.results = results
        self.name = name
        self.path_filter = path_filter
        self.add_directories = add_directories
        self.cancel_event = cancel_event
        self.on_error = on_error
        self._task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        self._task = asyncio.create_task(self.run(), name=self.name)
        return self._task

    def cancel(self) -> None:
        if self.cancel_event is not None:
            self.cancel_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def run(self) -> None:
        queue = self.queue
        results = self.results
        add_directories = self.add_directories
        cancel_event = self.cancel_event
        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                scan_path = await queue.get()
            except asyncio.QueueShutDown:
                break
            try:
                if cancel_event is not None and cancel_event.is_set():
                    break
                paths, dir_paths = await asyncio.to_thread(
                    self._scan_directory, scan_path, self.path_filter
                )
                if cancel_event is not None and cancel_event.is_set():
                    break
                if add_directories:
                    results.extend(dir_paths)
                results.extend(paths)
                try:
                    for path in dir_paths:
                        await queue.put(path)
                except asyncio.QueueShutDown:
                    break
            except Exception as error:
                if self.on_error is not None:
                    self.on_error(error)
                raise
            finally:
                queue.task_done()

    def _scan_directory(
        self, root: Path, path_filter: PathFilter | None = None
    ) -> tuple[list[Path], list[Path]]:
        """Perform a directory scan (done in a thread).

        Args:
            root: Path to scan.
            path_filter: PathFilter object.

        Returns:
            A tuple of lists of paths (FILES, DIRECTORIES)
        """
        if self.cancel_event is not None and self.cancel_event.is_set():
            return [], []
        try:
            paths = list(root.iterdir())
        except IOError:
            paths = []
        if self.cancel_event is not None and self.cancel_event.is_set():
            return [], []
        if path_filter is not None:
            paths = list(filterfalse(path_filter.match, paths))
        if self.cancel_event is not None and self.cancel_event.is_set():
            return [], []

        try:
            paths, dir_paths = partition(Path.is_dir, paths)
        except IOError:
            paths = []
            dir_paths = []
        return paths, dir_paths


async def scan(
    root: Path,
    *,
    max_simultaneous: int = 5,
    path_filter: PathFilter | None = None,
    add_directories: bool = False,
    max_duration: float | None = 5.0,
) -> list[Path]:
    """Scan a directory for paths.

    Args:
        root: Root directory to scan.
        max_simultaneous: Maximum number of scan jobs.
        path_filter: Path filter object.
        add_directories: Also collect directories?
        max_duration: Maximum time in seconds to scan for, or `None` for no maximum.

    Returns:
        A list of Paths.
    """
    queue: asyncio.Queue[Path] = asyncio.Queue()
    results: list[Path] = []
    cancel_event = threading.Event()
    first_error: Exception | None = None
    tasks: list[asyncio.Task[None]] = []

    def on_job_error(error: Exception) -> None:
        nonlocal first_error
        if cancel_event.is_set():
            return
        first_error = error
        cancel_event.set()
        queue.shutdown(immediate=True)
        current_task = asyncio.current_task()
        for task in tasks:
            if task is not current_task and not task.done():
                task.cancel()

    jobs = [
        ScanJob(
            f"scan-job #{index}",
            queue,
            results,
            path_filter=path_filter,
            add_directories=add_directories,
            cancel_event=cancel_event,
            on_error=on_job_error,
        )
        for index in range(max_simultaneous)
    ]
    try:
        await queue.put(root)
        tasks = [job.start() for job in jobs]
        if max_duration is not None:
            try:
                async with asyncio.timeout(max_duration):
                    await queue.join()
            except TimeoutError:
                pass
        else:
            await queue.join()
    finally:
        cancel_event.set()
        queue.shutdown(immediate=True)
        for job in jobs:
            job.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    if first_error is not None:
        raise first_error
    return results


class Scan:
    """A scan of a single directory."""

    def __init__(self, root: Path, on_complete: Callable[[Scan]]) -> None:
        self.root = root
        self._on_complete = on_complete
        self._complete_event = asyncio.Event()
        self._scan_result: list[Path] = []
        self._scan_task: asyncio.Task | None = None
        self._scan_time = time()

    @property
    def is_complete(self) -> bool:
        """Has the scan finished?"""
        return self._complete_event.is_set()

    def start(self) -> None:
        self._scan_time = time()
        self._scan_task = asyncio.create_task(self._run(), name=f"scan {self.root!s}")

    async def _run(self) -> None:
        await asyncio.to_thread(self._scan)
        self._complete_event.set()
        self._on_complete(self)

    def _scan(self) -> None:
        self._scan_result = list(self.root.iterdir())

    async def wait(self) -> list[Path]:
        """Get the result of the scan, potentially waiting for it to finish first.

        Returns:
            A list of paths in the root.
        """
        await self._complete_event.wait()
        assert self._scan_result is not None
        self._scan_task = None
        return self._scan_result


class DirectoryScanner:
    """Object to recursively scan a directory."""

    def __init__(self, root: PathLike) -> None:
        self.root = Path(root)
        self.directories: dict[Path, Scan] = {}

    async def scan(
        self, relative_directory_path: str, on_complete: Callable[[Scan]]
    ) -> Scan:
        """Get a scan.

        Scans are created on demand, or returned previously scanned.

        Args:
            relative_directory_path: A path relative to the root.
            on_complete: Callback when scan is complete, will be invoked with Scan instance.

        Returns:
            A scan instance.
        """
        scan_path = self.root / relative_directory_path
        if scan := self.directories.get(scan_path):
            if scan.is_complete:
                on_complete(scan)
        else:
            self.directories[scan_path] = scan = Scan(
                scan_path, on_complete=on_complete
            )
            scan.start()
        return scan


if __name__ == "__main__":
    import asyncio

    import contextlib
    from time import perf_counter
    from typing import Generator

    @contextlib.contextmanager
    def timer(subject: str = "time") -> Generator[None, None, None]:
        """print the elapsed time. (only used in debugging)"""
        start = perf_counter()
        yield
        elapsed = perf_counter() - start
        elapsed_ms = elapsed
        print(f"{subject} elapsed {elapsed_ms:.4f}s")

    from toad.path_filter import PathFilter

    scan_path = Path("~/projects/textual").expanduser()

    path_filter = PathFilter.from_git_root(scan_path)

    async def run():
        with timer("scan"):
            return await scan(scan_path, path_filter=path_filter)

    paths = asyncio.run(run())
    print(len(paths))
