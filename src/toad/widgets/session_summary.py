from textual.app import ComposeResult
from textual import getters
from textual import containers
from textual import widgets
from textual.content import Content
from textual.reactive import reactive
from textual.timer import Timer


from toad.widgets.condensed_path import CondensedPath
from toad.widgets.throbber import ThrobberVisual
from toad.session_tracker import SessionDetails, SessionState


class BusyIndicator(widgets.Static):
    def render(self) -> ThrobberVisual:
        return ThrobberVisual("━")

    def on_mount(self) -> None:
        self.auto_refresh = 1 / 4


STATE_LABELS: dict[SessionState, tuple[str, str]] = {
    "notready": ("○", "Not ready"),
    "busy": ("●", "Working"),
    "asking": ("?", "Needs input"),
    "idle": ("✓", "Idle"),
}
"""Glyph and text for each session state."""


class SessionSummary(containers.HorizontalGroup):
    session_details: reactive[SessionDetails | None] = reactive(
        None, always_update=True, recompose=True
    )

    title = getters.query_one(".title", widgets.Label)
    subtitle = getters.query_one(".subtitle", widgets.Label)
    current = reactive(False, toggle_class="-current")
    blink = reactive(False, toggle_class="-blink")

    def __init__(
        self,
        session_details: SessionDetails | None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self.blink_timer: Timer | None = None
        self.set_reactive(SessionSummary.session_details, session_details)

    def on_mount(self) -> None:

        def do_blink() -> None:
            self.blink = not self.blink

        self.blink_timer = self.set_interval(0.5, do_blink, pause=False)

    def compose(self) -> ComposeResult:
        if (session_details := self.session_details) is None:
            return
        self.remove_class(
            "-state-notready",
            "-state-busy",
            "-state-asking",
            "-state-idle",
            update=False,
        )
        self.add_class(f"-state-{session_details.state}")
        glyph, state_label = STATE_LABELS[session_details.state]

        yield widgets.Label(glyph, classes="icon")
        yield BusyIndicator()
        with containers.Grid(classes="details"):
            yield widgets.Label(session_details.title, classes="title", markup=False)
            yield widgets.Label(
                session_details.subtitle, classes="subtitle", markup=False
            )
            path = CondensedPath(session_details.path)
            # Set here because the default tooltip would be parsed as markup
            path.tooltip = Content(session_details.path) or None
            yield path
        with containers.VerticalGroup(classes="status"):
            yield widgets.Label(state_label, classes="state")
            yield widgets.Label("Current", classes="current")


if __name__ == "__main__":
    from textual.app import App

    session_details = SessionDetails(
        0,
        "mode",
        title="Building BMI calculator",
        subtitle="Claude Code",
    )

    class SessionApp(App):
        CSS_PATH = "../toad.tcss"
        CSS = """
        Screen {
            layout: horizontal;
        }
        """

        def compose(self) -> ComposeResult:
            yield SessionSummary(session_details, classes="-state-busy")
            yield SessionSummary(session_details, classes="-state-asking")
            yield SessionSummary(session_details, classes="-state-idle")

    SessionApp().run()
