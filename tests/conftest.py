import pytest

from ui_support import stub_side_effects


@pytest.fixture(autouse=True)
def isolate_user_state(tmp_path, monkeypatch):
    """Keep tests away from the user's settings, database, shell, agents, and network."""
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    stub_side_effects(monkeypatch.setattr)
