"""This fork sends nothing to the upstream project unless the user asks it to."""

from __future__ import annotations

import importlib.util
import json

import httpx
import pytest

from toad import paths
from toad.app import ToadApp

from test_ui_contract import drive
from test_ui_contract import project  # noqa: F401
from ui_support import collect_settings, make_app

# The test fixtures replace this with a stub
REAL_CAPTURE_EVENT = ToadApp.capture_event


class RecordingClient:
    """Stands in for `httpx.AsyncClient`, and records what would be sent."""

    posts: list[str] = []
    gets: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        pass

    async def post(self, url, **kwargs) -> None:
        self.posts.append(str(url))

    async def get(self, url, **kwargs) -> None:
        self.gets.append(str(url))


def write_settings(**settings) -> None:
    (paths.get_config() / "toad.json").write_text(json.dumps(settings), "utf-8")


def test_usage_data_is_off_by_default():
    assert collect_settings()["statistics.allow_collect"] == ["boolean", False]


@pytest.mark.parametrize(
    "statistics", [None, {"allow_collect": False}, {"allow_collect": "false"}]
)
def test_nothing_is_sent_unless_usage_data_is_turned_on(
    project, monkeypatch, statistics
):
    monkeypatch.setattr(ToadApp, "capture_event", REAL_CAPTURE_EVENT)
    monkeypatch.setattr(httpx, "AsyncClient", RecordingClient)
    RecordingClient.posts, RecordingClient.gets = [], []

    async def steps(pilot) -> None:
        app = pilot.app
        # The start-up event, and anything else started in the first second
        await pilot.pause(1.5)
        await app.capture_event("test-event").wait()
        assert RecordingClient.posts == [] and RecordingClient.gets == []
        # No id is made for a user who is not sending anything
        assert not app.settings.get("anon_id", str, expand=False)

        app.settings.set("statistics.allow_collect", True)
        await app.capture_event("test-event").wait()
        assert len(RecordingClient.posts) == 1 and RecordingClient.gets == []

        # Off again stops it
        app.settings.set("statistics.allow_collect", False)
        await app.capture_event("test-event").wait()
        assert len(RecordingClient.posts) == 1

    app = make_app(project, mode=None)
    # With nothing about usage data (like the user's own file), false, or a string
    settings = {"ui": {"theme": "tokyo-night"}}
    if statistics is not None:
        settings["statistics"] = statistics
    write_settings(**settings)
    drive(app, steps)


def test_there_is_no_upstream_version_check():
    assert importlib.util.find_spec("toad.version") is None
    assert not hasattr(ToadApp, "run_version_check")
    assert not hasattr(ToadApp, "update_required")
