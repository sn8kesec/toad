"""Regression tests for lazy PathSearch scanning and state management."""

from __future__ import annotations

import asyncio
from pathlib import Path

from toad import directory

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
