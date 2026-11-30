"""Regression tests for lazy PathSearch scanning and state management."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading

from toad import directory
from toad.fuzzy_index import FuzzyIndex
from toad.widgets.path_search import PathSearch

from test_ui_contract import drive
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for


def test_launch_does_not_scan_and_at_triggers_lazy_scan(project: Path, monkeypatch) -> None:
    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search
        await pilot.pause(0.3)
        assert scanned == []
        assert not path_search.loaded

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: (
                bool(scanned)
                and path_search.loaded
                and path_search.option_list._cover_widget is None
            ),
        )
        assert scanned == [project]
        assert "src/main.py" in path_search.display_paths
        assert any(option.id == "src/main.py" for option in path_search.option_list.options)

    drive(make_app(project, mode=None), steps)


def test_empty_project_completes_loading(tmp_path: Path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        path_search = pilot.app.screen.conversation.prompt.path_search
        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        await pilot.pause()
        assert scanned == [empty]
        assert path_search.paths == []
        assert path_search.option_list._cover_widget is None

    drive(make_app(empty, mode=None), steps)


def test_reopen_reuses_cached_paths_without_rescanning(
    project: Path, monkeypatch
) -> None:
    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert len(scanned) == 1

        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)

        await pilot.press("@")
        await pilot.pause(0.2)
        assert prompt.show_path_search
        assert len(scanned) == 1
        assert path_search.loaded
        assert any(option.id == "src/main.py" for option in path_search.option_list.options)

    drive(make_app(project, mode=None), steps)


def test_project_directory_updated_closed_vs_open(project: Path, monkeypatch) -> None:
    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert len(scanned) == 1

        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)

        (project / "added_while_closed.py").write_text("a = 1\n")
        prompt.project_directory_updated()
        await pilot.pause(0.2)
        assert len(scanned) == 1
        assert not path_search.loaded

        await pilot.press("@")
        await wait_for(pilot, lambda: len(scanned) == 2 and path_search.loaded)
        await pilot.pause()
        assert "added_while_closed.py" in path_search.display_paths

        (project / "added_while_open.py").write_text("b = 2\n")
        prompt.project_directory_updated()
        await wait_for(pilot, lambda: len(scanned) == 3 and "added_while_open.py" in path_search.display_paths)

    drive(make_app(project, mode=None), steps)


def test_project_path_change_closed_vs_open(tmp_path: Path, monkeypatch) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_c = tmp_path / "proj_c"
    proj_a.mkdir()
    proj_b.mkdir()
    proj_c.mkdir()
    (proj_a / "alpha.py").write_text("a = 1\n")
    (proj_b / "beta.py").write_text("b = 2\n")
    (proj_c / "gamma.py").write_text("c = 3\n")

    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        path_search = prompt.path_search
        await pilot.pause(0.2)
        assert scanned == []

        conversation.project_path = proj_b
        await pilot.pause(0.2)
        assert scanned == []
        assert path_search.root == proj_b
        assert not path_search.loaded

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert scanned == [proj_b]
        assert "beta.py" in path_search.display_paths
        assert "alpha.py" not in path_search.display_paths

        conversation.project_path = proj_c
        await wait_for(
            pilot,
            lambda: len(scanned) == 2 and path_search.loaded and "gamma.py" in path_search.display_paths,
        )
        assert scanned[-1] == proj_c
        assert "beta.py" not in path_search.display_paths

    drive(make_app(proj_a, mode=None), steps)


def test_closing_mid_scan_cancels_scan_and_resets_loading(
    project: Path, monkeypatch
) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    gate = asyncio.Event()
    original_scan = directory.scan
    calls = 0

    async def controllable_scan(root: Path, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            try:
                await gate.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", controllable_scan)

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert path_search.option_list._cover_widget is not None

        await pilot.press("escape")
        await asyncio.wait_for(cancelled.wait(), timeout=2.0)
        await wait_for(
            pilot,
            lambda: (
                not prompt.show_path_search
                and path_search.option_list._cover_widget is None
            ),
        )
        assert not path_search.loaded

        gate.set()
        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: (
                calls == 2
                and path_search.loaded
                and path_search.option_list._cover_widget is None
            ),
        )

    drive(make_app(project, mode=None), steps)


def test_typing_while_scan_in_flight_filters_results(
    project: Path, monkeypatch
) -> None:
    (project / "alpha.py").write_text("a = 1\n")
    (project / "zebra.py").write_text("z = 1\n")
    started = asyncio.Event()
    release = asyncio.Event()
    original_scan = directory.scan

    async def gated_scan(root: Path, **kwargs):
        started.set()
        await release.wait()
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", gated_scan)

    async def steps(pilot) -> None:
        path_search = pilot.app.screen.conversation.prompt.path_search
        await pilot.press("@")
        await asyncio.wait_for(started.wait(), timeout=2.0)

        await pilot.press(*"zbr")
        await wait_for(pilot, lambda: path_search.input.value == "zbr")
        assert path_search.input.has_focus

        release.set()
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        await pilot.pause()

        option_ids = [option.id for option in path_search.option_list.options]
        assert "zebra.py" in option_ids
        assert "alpha.py" not in option_ids

    drive(make_app(project, mode=None), steps)


def test_reopen_after_tree_picker_resets_to_fuzzy_input(project: Path) -> None:
    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(pilot, lambda: path_search.input.has_focus)

        await pilot.press("tab")
        await wait_for(pilot, lambda: path_search.show_tree_picker and path_search.tree_view.has_focus)

        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)

        await pilot.press("@")
        await wait_for(pilot, lambda: prompt.show_path_search and path_search.input.has_focus)
        assert not path_search.show_tree_picker

    drive(make_app(project, mode=None), steps)


def test_unmount_mid_scan_cancels_scan(project: Path, monkeypatch) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    gate = asyncio.Event()

    async def blocked_scan(root: Path, **kwargs):
        started.set()
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return []

    monkeypatch.setattr(directory, "scan", blocked_scan)

    async def steps(pilot) -> None:
        await pilot.press("@")
        await asyncio.wait_for(started.wait(), timeout=2.0)

    drive(make_app(project, mode=None), steps)
    assert cancelled.is_set()


def test_relative_project_path_opens_path_search(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    rel_proj = tmp_path / "rel_proj"
    (rel_proj / ".git").mkdir(parents=True)
    (rel_proj / ".gitignore").write_text("*.log\n")
    (rel_proj / "rel.py").write_text("x = 1\n")
    (rel_proj / "skip.log").write_text("ignored\n")

    rel_proj_two = tmp_path / "rel_proj_two"
    rel_proj_two.mkdir()
    (rel_proj_two / "second.py").write_text("y = 2\n")

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        path_search = conversation.prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert "rel.py" in path_search.display_paths
        assert "skip.log" not in path_search.display_paths

        conversation.project_path = Path("rel_proj_two")
        await wait_for(
            pilot,
            lambda: (
                path_search.loaded
                and "second.py" in path_search.display_paths
                and path_search.option_list._cover_widget is None
            ),
        )
        assert "rel.py" not in path_search.display_paths

    drive(make_app(Path("rel_proj"), mode=None), steps)


def test_project_path_change_followed_by_close_same_tick_does_not_scan(
    tmp_path: Path, monkeypatch
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "alpha.py").write_text("a = 1\n")
    (proj_b / "beta.py").write_text("b = 2\n")

    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert scanned == [proj_a]

        conversation.project_path = proj_b
        prompt.show_path_search = False
        await pilot.pause(0.2)

        assert scanned == [proj_a]
        assert not path_search.loaded
        assert not prompt.show_path_search

    drive(make_app(proj_a, mode=None), steps)


def test_project_path_change_close_reopen_same_tick_scans_once(
    tmp_path: Path, monkeypatch
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "alpha.py").write_text("a = 1\n")
    (proj_b / "beta.py").write_text("b = 2\n")

    scanned: list[Path] = []
    original_scan = directory.scan

    async def record_scan(root: Path, **kwargs):
        scanned.append(root)
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", record_scan)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert scanned == [proj_a]

        conversation.project_path = proj_b
        prompt.show_path_search = False
        prompt.show_path_search = True
        await wait_for(
            pilot,
            lambda: (
                path_search.loaded
                and "beta.py" in path_search.display_paths
                and path_search.option_list._cover_widget is None
            ),
        )
        await pilot.pause(0.2)
        assert scanned.count(proj_b) == 1

    drive(make_app(proj_a, mode=None), steps)


def test_typing_during_slow_rescan_after_root_switch_ignores_old_fuzzy_index(
    tmp_path: Path, monkeypatch
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "alpha_secret.py").write_text("a = 1\n")
    (proj_b / "beta.py").write_text("b = 2\n")

    started = asyncio.Event()
    release = asyncio.Event()
    original_scan = directory.scan

    async def gated_scan(root: Path, **kwargs):
        if root == proj_b:
            started.set()
            await release.wait()
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", gated_scan)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        path_search = conversation.prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: (
                path_search.loaded
                and "alpha_secret.py" in path_search.display_paths
                and path_search.option_list._cover_widget is None
            ),
        )

        conversation.project_path = proj_b
        await asyncio.wait_for(started.wait(), timeout=2.0)

        await pilot.press(*"alpha")
        await wait_for(pilot, lambda: path_search.input.value == "alpha")
        await pilot.pause(0.1)
        assert list(path_search.option_list.options) == []

        release.set()
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        assert list(path_search.option_list.options) == []

    drive(make_app(proj_a, mode=None), steps)


def test_fuzzy_match_paths_over_20_paths_cancel_invalidate_and_unmount(
    tmp_path: Path, monkeypatch
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    for index in range(30):
        (proj_a / f"file_{index:02d}.py").write_text("x = 1\n")
    (proj_b / "other.py").write_text("y = 2\n")

    original_fuzzy_match = PathSearch.fuzzy_match_paths
    entered = threading.Event()
    release = threading.Event()

    def gated_fuzzy_match(self: PathSearch, search: str, paths: list[str]):
        entered.set()
        release.wait(10)
        return original_fuzzy_match(self, search, paths)

    async def steps_invalidate(pilot) -> None:
        conversation = pilot.app.screen.conversation
        path_search = conversation.prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )

        monkeypatch.setattr(PathSearch, "fuzzy_match_paths", gated_fuzzy_match)
        path_search.input.value = "file"
        while not entered.is_set():
            await asyncio.sleep(0.01)

        conversation.project_path = proj_b
        release.set()
        await wait_for(
            pilot,
            lambda: (
                path_search.loaded
                and "other.py" in path_search.display_paths
                and path_search.option_list._cover_widget is None
            ),
        )
        await pilot.pause(0.1)
        assert "file" not in path_search.search_cache
        option_ids = [option.id for option in path_search.option_list.options]
        assert not any(option_id and option_id.startswith("file_") for option_id in option_ids)

    try:
        drive(make_app(proj_a, mode=None), steps_invalidate)
    finally:
        release.set()

    entered_unmount = threading.Event()
    release_unmount = threading.Event()

    def gated_fuzzy_match_unmount(self: PathSearch, search: str, paths: list[str]):
        entered_unmount.set()
        release_unmount.wait(10)
        return original_fuzzy_match(self, search, paths)

    async def steps_unmount(pilot) -> None:
        app = pilot.app
        first_mode = app.current_mode
        assert first_mode is not None
        path_search = app.screen.conversation.prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )

        monkeypatch.setattr(PathSearch, "fuzzy_match_paths", gated_fuzzy_match_unmount)
        search_task = asyncio.create_task(path_search.search("file"))
        while not entered_unmount.is_set():
            await asyncio.sleep(0.01)

        await app.new_session_screen(app.get_main_screen)
        await wait_for(pilot, lambda: app.current_mode != first_mode)
        app.session_tracker.close_session(first_mode)
        await app.remove_mode(first_mode)
        await wait_for(
            pilot,
            lambda: not path_search.is_attached and path_search.pool._shutdown,
        )

        release_unmount.set()
        await asyncio.wait_for(search_task, timeout=2.0)
        await pilot.pause(0.1)
        assert pilot.app.is_running and pilot.app.return_code is None

    monkeypatch.setattr(PathSearch, "fuzzy_match_paths", original_fuzzy_match)
    try:
        drive(make_app(proj_a, mode=None), steps_unmount)
    finally:
        release_unmount.set()


def test_invalidation_mid_show_and_update_paths_clears_loading_and_discards_stale_paths(
    tmp_path: Path, monkeypatch
) -> None:
    proj_u2b = tmp_path / "proj_u2b"
    proj_u2b.mkdir()
    (proj_u2b / "alpha.py").write_text("a = 1\n")

    u1_started = asyncio.Event()
    u1_release = asyncio.Event()
    original_update_paths = FuzzyIndex.update_paths
    update_calls = 0

    async def gated_update_paths(self: FuzzyIndex, paths: list[str]) -> None:
        nonlocal update_calls
        update_calls += 1
        if update_calls == 1:
            u1_started.set()
            await u1_release.wait()
        await original_update_paths(self, paths)

    monkeypatch.setattr(FuzzyIndex, "update_paths", gated_update_paths)

    async def steps_u2b_close(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await asyncio.wait_for(u1_started.wait(), timeout=2.0)

        await pilot.press("escape")
        prompt.project_directory_updated()
        u1_release.set()
        await wait_for(
            pilot,
            lambda: (
                not prompt.show_path_search
                and path_search.option_list._cover_widget is None
            ),
        )
        assert not path_search.loaded

    try:
        drive(make_app(proj_u2b, mode=None), steps_u2b_close)
    finally:
        u1_release.set()

    update_calls = 0
    u1_started = asyncio.Event()
    u1_release = asyncio.Event()
    s2_started = asyncio.Event()
    s2_release = asyncio.Event()
    scan_calls = 0
    original_scan = directory.scan

    async def gated_scan(root: Path, **kwargs):
        nonlocal scan_calls
        scan_calls += 1
        if scan_calls == 2:
            s2_started.set()
            await s2_release.wait()
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", gated_scan)

    async def steps_generation_isolation(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await asyncio.wait_for(u1_started.wait(), timeout=2.0)

        await pilot.press("escape")
        prompt.project_directory_updated()
        await pilot.press("@")
        await asyncio.wait_for(s2_started.wait(), timeout=2.0)

        u1_release.set()
        await pilot.pause(0.1)
        assert path_search.option_list._cover_widget is not None

        s2_release.set()
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )

    try:
        drive(make_app(proj_u2b, mode=None), steps_generation_isolation)
    finally:
        u1_release.set()
        s2_release.set()

    monkeypatch.setattr(FuzzyIndex, "update_paths", original_update_paths)
    monkeypatch.setattr(directory, "scan", original_scan)

    proj_u9 = tmp_path / "proj_u9"
    proj_u9.mkdir()
    old_file = proj_u9 / "old.py"
    old_file.write_text("old = 1\n")

    show_entered = threading.Event()
    show_release = threading.Event()
    original_to_thread = asyncio.to_thread
    hooked = False

    async def gated_to_thread(func, /, *args, **kwargs):
        nonlocal hooked
        if not hooked and getattr(func, "__name__", None) == "make_display_paths":
            hooked = True

            def wrapped():
                show_entered.set()
                show_release.wait(10)
                return func()

            return await original_to_thread(wrapped)
        return await original_to_thread(func, *args, **kwargs)

    async def steps_u9(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search
        monkeypatch.setattr(asyncio, "to_thread", gated_to_thread)

        await pilot.press("@")
        while not show_entered.is_set():
            await asyncio.sleep(0.01)

        await pilot.press("escape")
        assert not prompt.show_path_search
        old_file.unlink()
        (proj_u9 / "new.py").write_text("new = 2\n")
        prompt.project_directory_updated()
        assert path_search._cache_version > 0
        show_release.set()

        await wait_for(
            pilot,
            lambda: (
                not prompt.show_path_search
                and path_search.option_list._cover_widget is None
            ),
        )
        await pilot.pause(0.1)
        assert "old.py" not in path_search.display_paths
        assert path_search.option_list._cover_widget is None

    try:
        drive(make_app(proj_u9, mode=None), steps_u9)
    finally:
        show_release.set()


def test_project_directory_tree_updates_path_filter_on_root_switch(
    tmp_path: Path,
) -> None:
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_c = tmp_path / "proj_c"
    for proj in (proj_a, proj_b, proj_c):
        (proj / ".git").mkdir(parents=True)
    (proj_a / ".gitignore").write_text("*.log\n")
    (proj_a / "keep.tmp").write_text("a\n")
    (proj_a / "skip.log").write_text("b\n")

    (proj_b / ".gitignore").write_text("*.tmp\n")
    (proj_b / "keep.log").write_text("c\n")
    (proj_b / "skip.tmp").write_text("d\n")

    (proj_c / "gamma.py").write_text("e\n")

    def tree_labels(tree) -> set[str]:
        return {str(child.label) for child in tree.root.children}

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        path_search = prompt.path_search
        tree = path_search.tree_view

        await pilot.press("@")
        await pilot.press("tab")
        await wait_for(
            pilot,
            lambda: (
                path_search.show_tree_picker
                and "keep.tmp" in tree_labels(tree)
            ),
        )
        assert "skip.log" not in tree_labels(tree)

        conversation.project_path = proj_b
        await wait_for(
            pilot,
            lambda: (
                tree.root.data is not None
                and tree.root.data.path == proj_b.resolve()
                and "keep.log" in tree_labels(tree)
            ),
        )
        assert "skip.tmp" not in tree_labels(tree)

        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)

        conversation.project_path = proj_a
        await pilot.press("@")
        await pilot.press("tab")
        await wait_for(pilot, lambda: "keep.tmp" in tree_labels(tree))

        conversation.project_path = proj_b
        conversation.project_path = proj_c
        await wait_for(
            pilot,
            lambda: (
                tree.root.data is not None
                and tree.root.data.path == proj_c.resolve()
                and "gamma.py" in tree_labels(tree)
            ),
        )
        assert "keep.log" not in tree_labels(tree)

    drive(make_app(proj_a, mode=None), steps)


def test_scan_exception_resets_loading_and_keeps_app_running(
    project: Path, monkeypatch
) -> None:
    original_scan = directory.scan
    should_fail = True

    async def flaky_scan(root: Path, **kwargs):
        if should_fail:
            raise RuntimeError("disk [on] fire")
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", flaky_scan)

    async def steps(pilot) -> None:
        nonlocal should_fail
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search

        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.option_list._cover_widget is None,
        )
        await pilot.pause(0.1)
        assert pilot.app.is_running and pilot.app.return_code is None
        assert not path_search.loaded
        assert path_search.option_list._cover_widget is None

        should_fail = False
        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)
        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: (
                path_search.loaded
                and "src/main.py" in path_search.display_paths
                and path_search.option_list._cover_widget is None
            ),
        )

    drive(make_app(project, mode=None), steps)


def test_query_typed_during_a_rescan_gets_the_new_files(
    project: Path, monkeypatch
) -> None:
    """Scores of the old index are not kept for the new one."""
    for index in range(30):
        (project / f"widget_{index}.py").write_text("")
    original_scan = directory.scan
    hold = asyncio.Event()
    hold.set()

    async def held_scan(root: Path, **kwargs):
        await hold.wait()
        return await original_scan(root, **kwargs)

    monkeypatch.setattr(directory, "scan", held_scan)

    async def steps(pilot) -> None:
        prompt = pilot.app.screen.conversation.prompt
        path_search = prompt.path_search
        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        hold.clear()
        (project / "widget_1.py").unlink()
        (project / "widget_new.py").write_text("")
        prompt.project_directory_updated()
        await pilot.pause(0.1)
        path_search.input.value = "widget"
        await wait_for(pilot, lambda: "widget" in path_search.search_cache)
        hold.set()
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        await wait_for(
            pilot,
            lambda: "widget" in path_search.search_cache
            and {"widget_new.py"}
            <= {path for *_, path in path_search.search_cache["widget"]},
        )
        paths = {path for *_, path in path_search.search_cache["widget"]}
        assert "widget_1.py" not in paths

    drive(make_app(project, mode=None), steps)


def test_search_failure_is_shown_and_not_cached(project: Path, monkeypatch) -> None:
    for index in range(30):
        (project / f"widget_{index}.py").write_text("")

    def fail(self, search, paths):
        raise RecursionError("too deep")

    async def steps(pilot) -> None:
        path_search = pilot.app.screen.conversation.prompt.path_search
        await pilot.press("@")
        await wait_for(
            pilot,
            lambda: path_search.loaded and path_search.option_list._cover_widget is None,
        )
        monkeypatch.setattr(PathSearch, "fuzzy_match_paths", fail)
        path_search.input.value = "widget"
        await wait_for(pilot, lambda: len(pilot.app._notifications) > 0)
        assert "widget" not in path_search.search_cache
        assert path_search.option_list.option_count == 0

    drive(make_app(project, mode=None), steps)


def test_sidebar_file_under_a_symlinked_project(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "file.py").write_text("")
    link = tmp_path / "link"
    link.symlink_to(real)

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        conversation.set_reactive(type(conversation).project_path, link)
        conversation.insert_path_into_prompt(real.resolve() / "file.py")
        assert conversation.prompt.text == "@file.py "

    drive(make_app(link, mode=None), steps)


def test_file_change_while_open_is_seen_at_the_next_open(project: Path) -> None:
    from toad.directory_watcher import DirectoryChanged

    async def steps(pilot) -> None:
        conversation = pilot.app.screen.conversation
        prompt = conversation.prompt
        path_search = prompt.path_search

        def ready() -> bool:
            return path_search.loaded and path_search.option_list._cover_widget is None

        await pilot.press("@")
        await wait_for(pilot, ready)
        (project / "made_outside.py").write_text("")
        conversation.on_directory_changed(DirectoryChanged())
        await pilot.press("escape")
        await wait_for(pilot, lambda: not prompt.show_path_search)
        assert not path_search.loaded
        prompt.prompt_text_area.clear()
        await pilot.press("@")
        await wait_for(pilot, ready)
        assert "made_outside.py" in path_search.display_paths

    drive(make_app(project, mode=None), steps)
