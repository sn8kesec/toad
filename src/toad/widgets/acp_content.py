from pathlib import Path

from textual import containers
from textual.app import ComposeResult
from textual import widgets


from toad.acp.protocol import ToolCallContent


class ACPToolCallContent(containers.VerticalGroup):

    def __init__(
        self,
        content: list[ToolCallContent],
        *,
        project_path: Path | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        self._content = content
        self._project_path = project_path
        super().__init__(id=id, classes=classes)

    def compose(self) -> ComposeResult:
        for content in self._content:
            match content:
                case {
                    "type": "content",
                    "content": {
                        "type": "text",
                        "text": text,
                    },
                }:
                    yield widgets.Markdown(text)
                case {
                    "type": "diff",
                    "newText": new_text,
                    "path": path,
                }:
                    from toad.display_path import get_display_path
                    from toad.widgets.diff_view import make_diff

                    # The old text is optional, and missing for a new file
                    old_text = content.get("oldText")
                    path, outside = get_display_path(path, self._project_path)
                    yield make_diff(path, path, old_text, new_text, outside=outside)
