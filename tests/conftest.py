from typing import Iterator

import pytest

from ui_support import SideEffects, stub_side_effects


@pytest.fixture(autouse=True)
def side_effects(tmp_path, monkeypatch) -> Iterator[SideEffects]:
    """Keep tests away from the user's settings, database, shell, agents, and network."""
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    effects = stub_side_effects(monkeypatch.setattr)
    yield effects
    assert effects.refused == []
