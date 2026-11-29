from textual import containers
from textual import events
from textual import widgets
from textual.app import ComposeResult

from toad.screens.base import ToadModal
from toad.widgets.mandelbrot import Mandelbrot


class FractalModal(ToadModal[None]):
    """The Mandelbrot set, with zoom."""

    CSS = """
    FractalModal {
        align: center middle;
        #container {
            width: 58;
            max-width: 100%;
            height: auto;
            max-height: 100%;
            padding: 0 1;
            border: round $ui-line;
            background: $background;
        }
        Mandelbrot {
            border: none;
            height: 17;
        }
        #help {
            color: $ui-muted;
            text-align: center;
        }
    }
    """

    def compose(self) -> ComposeResult:
        with containers.VerticalGroup(id="container"):
            yield Mandelbrot()
            yield widgets.Static(
                "Click and hold to zoom, ctrl+click to zoom out\nesc Close",
                id="help",
                markup=False,
            )

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
