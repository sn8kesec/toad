import pytest

from toad.app import ToadApp


@pytest.fixture(autouse=True)
def isolate_user_state(tmp_path, monkeypatch):
    """Keep tests away from the user's settings, database, and usage collection."""
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    monkeypatch.setattr(ToadApp, "capture_event", lambda *args, **kwargs: None)
