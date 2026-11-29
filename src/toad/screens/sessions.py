from textual.app import ComposeResult
from textual.binding import Binding
from textual import events
from textual.events import ScreenResume
from textual import getters
from textual.widget import Widget
from textual import widgets
from textual import on


from toad.app import ToadApp
from toad.screens.base import ToadModal
from toad.widgets.grid_select import GridSelect
from toad.widgets.session_grid_select import SessionGridSelect
from toad.widgets.session_summary import SessionSummary


INSTRUCTIONS_NO_SESSIONS = """\
No sessions yet. Start one from Home:

[b]space[/b]      Launch the highlighted agent
[b]1-9 a-f[/b]    Launch one of your agents
[b]ctrl+r[/b]     Resume a previous session

Press [b]h[/b] for Home, or [b]esc[/b] to go back."""

HINT = "[b]1-9[/b] switch to a session   [b]h[/b] Home   [b]esc[/b] back"


class SessionsScreen(ToadModal[str]):
    CSS_PATH = "sessions.tcss"
    BINDINGS = [
        Binding("escape", "dismiss", "Dismiss"),
        Binding("h", "home", "Home"),
    ]

    app: getters.app[ToadApp] = getters.app(ToadApp)
    session_grid_select = getters.query_one(SessionGridSelect)

    def compose(self) -> ComposeResult:
        yield widgets.Label("Sessions", id="title")
        yield widgets.Static(INSTRUCTIONS_NO_SESSIONS, classes="instructions")
        yield SessionGridSelect(self.app.session_tracker)
        yield widgets.Static(HINT, id="hint")
        yield widgets.Footer()

    def action_home(self) -> None:
        self.dismiss("store")

    def on_key(self, event: events.Key) -> None:
        """A digit switches to the session in that position."""
        if event.character is None or event.character not in "123456789":
            return
        sessions = self.app.session_tracker.ordered_sessions
        index = int(event.character) - 1
        if index < len(sessions):
            event.stop()
            self.dismiss(sessions[index].mode_name)

    @property
    def focus_chain(self) -> list[Widget]:
        return [self.session_grid_select]

    def _on_screen_resume(self, event: ScreenResume) -> None:
        current_mode = self.app.screen_stack[0].id
        for instructions in self.query(".instructions"):
            instructions.display = not self.session_grid_select.children
        self.query_one("#hint").display = bool(self.session_grid_select.children)
        if current_mode is not None:
            self.session_grid_select.update_current(current_mode)
        # An empty grid is hidden, which AUTO_FOCUS skips before the styles update
        if self.session_grid_select.children:
            self.call_after_refresh(self.session_grid_select.focus)

    def _on_screen_suspend(self) -> None:
        current_mode = self.app.screen_stack[0].id
        if current_mode is not None:
            self.session_grid_select.update_current(current_mode)

    @on(GridSelect.Selected)
    def on_selected(self, event: GridSelect.Selected) -> None:
        if (
            isinstance(event.widget, SessionSummary)
            and event.widget.session_details is not None
        ):
            self.dismiss(event.widget.session_details.mode_name)
