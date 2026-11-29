"""Base classes for screens that use the shared control styles in toad.tcss."""

from textual.screen import ModalScreen, Screen, ScreenResultType


class ToadScreen(Screen[ScreenResultType]):
    """A screen with the shared control styles."""


class ToadModal(ModalScreen[ScreenResultType]):
    """A modal screen with the shared control styles."""
