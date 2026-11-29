from textual.content import Content
from textual_diff_view import DiffView

from toad.app import ToadApp
from toad.display_path import visible


class ToadDiffView(DiffView):
    """A diff with a plain path as its title."""

    outside = False
    """Is the file outside of the project?"""

    def get_title(self) -> Content:
        additions, removals = self.counts
        title = Content.from_markup(
            "$path ([$text-success][b]+$additions[/b][/], [$text-error][b]-$removals[/b][/])",
            path=visible(self.path_modified),
            additions=additions,
            removals=removals,
        )
        if self.outside:
            title = Content.assemble(
                title, " ", ("outside project", "bold $text-warning")
            )
        return title.stylize_before("$text")


def make_diff(
    path_original: str,
    path_modified: str,
    code_before: str | None,
    code_after: str | None,
    id: str | None = None,
    classes: str | None = None,
    outside: bool = False,
) -> DiffView:
    """Make a diff view widget, configured with app settings.

    Args:
        app: Instance of the app.
        path_original: Path to the original file.
        path_modified: Path to the modified file.,
        code_before: Original code.
        code_after: Modified code.
        id: Textual CSS ID.
        classes: Textual CSS classses.
        outside: Is the file outside of the project?

    Returns:
        A diff view widget.
    """
    split = False
    annotations = False
    auto_split = False
    wrap = False
    from textual._context import active_app

    try:
        app = active_app.get()
    except LookupError:
        pass
    else:
        if isinstance(app, ToadApp):
            diff_view_setting = app.settings.get("diff.view", str)
            split = diff_view_setting == "split"
            auto_split = diff_view_setting == "auto"
            wrap = app.settings.get("diff.wrap") == "wrap"
            annotations = app.settings.get("diff.annotations", bool)

    diff_view = ToadDiffView(
        path_original,
        path_modified,
        code_before or "",
        code_after or "",
        classes=classes,
        id=id,
        split=split,
        annotations=annotations,
        auto_split=auto_split,
        wrap=wrap,
    )
    diff_view.outside = outside

    return diff_view
