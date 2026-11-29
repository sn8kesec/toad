from textual import containers
from textual import widgets
from textual.app import ComposeResult
from textual.binding import Binding

from toad.screens.base import ToadModal
from toad.widgets.mandelbrot import Mandelbrot


class FractalModal(ToadModal[None]):
    """The Mandelbrot set, with zoom."""

    BINDINGS = [Binding("escape", "dismiss(None)", "Close", show=False)]

    CSS = """
    FractalModal {
        align: center middle;
        #container {
            width: 58;
            max-width: 100%;
            height: 21;
            max-height: 100%;
            padding: 0 1;
            border: round $ui-line;
            background: $background;
        }
        Mandelbrot {
            border: none;
            height: 1fr;
        }
        #help {
            color: $ui-muted;
            text-align: center;
        }
    }
    """

    def compose(self) -> ComposeResult:
        with containers.Vertical(id="container"):
            yield Mandelbrot()
            yield widgets.Static(
                "Click and hold to zoom, ctrl+click to zoom out\nesc Close",
                id="help",
                markup=False,
            )
