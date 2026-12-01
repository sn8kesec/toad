from pathlib import Path
from typing import Iterable

import asyncio

from textual import work
from textual.binding import Binding
from textual.widgets import DirectoryTree, Tree
from textual.widgets.directory_tree import DirEntry

from toad.path_filter import PathFilter


class ProjectDirectoryTree(DirectoryTree):
    BINDING_GROUP_TITLE = "Tree view"
    ICON_NODE = "▸ "
    ICON_NODE_EXPANDED = "▾ "
    ICON_FILE = "  "
    HELP = """\
## Project files

This shows the files in your project directory.

- **cursor keys** navigation
- **Enter** expand folder
"""
    BINDINGS = [
        Binding(
            "ctrl+c",
            "dismiss",
            "Interrupt",
            tooltip="Interrupt running command",
            show=False,
        ),
        Binding("ctrl+r", "refresh", "Refresh", tooltip="Refresh file view", show=True),
    ]

    def __init__(
        self,
        path: str | Path,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
    ) -> None:
        self.path_filter: PathFilter | None = None
        path = Path(path).resolve() if isinstance(path, str) else path.resolve()
        super().__init__(path, name=name, id=id, classes=classes, disabled=disabled)

    def watch_path(self) -> None:  # type: ignore[override]
        """Watch for changes to the `path` of the directory tree.

        If the path is changed the directory tree will be repopulated using
        the new value as the root.
        """
        if self.is_attached:
            self._reload_for_path()

    @work(exclusive=True, group="watch_path")
    async def _reload_for_path(self) -> None:
        """Recompute path filter and reload the tree for the current path."""
        path = Path(self.path) if isinstance(self.path, str) else self.path
        resolved = await asyncio.to_thread(path.resolve)
        path_filter = await asyncio.to_thread(PathFilter.from_git_root, resolved)
        has_cursor = self.cursor_node is not None
        async with self.lock:
            # A filter only matches paths under its own root
            self.path_filter = path_filter
            self.reset_node(self.root, str(resolved), DirEntry(self.PATH(resolved)))
        await self.reload()
        if has_cursor:
            self.cursor_line = 0
        self.scroll_to(0, 0, animate=False)

    async def on_mount(self) -> None:
        path = Path(self.path) if isinstance(self.path, str) else self.path
        resolved = await asyncio.to_thread(path.resolve)
        path_filter = await asyncio.to_thread(PathFilter.from_git_root, resolved)
        if Path(self.path) == path:
            self.path_filter = path_filter

    async def _on_tree_node_expanded(self, event: Tree.NodeExpanded[DirEntry]) -> None:
        # The base class reports a directory that was removed as a selected file
        if event.node.data is not None and not await asyncio.to_thread(
            self._safe_is_dir, event.node.data.path
        ):
            event.prevent_default()
            event.stop()

    async def _on_tree_node_selected(self, event: Tree.NodeSelected[DirEntry]) -> None:
        if event.node.allow_expand:
            await self._on_tree_node_expanded(event)  # type: ignore[arg-type]

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        """Filter the paths before adding them to the tree.

        Args:
            paths: The paths to be filtered.

        Returns:
            The filtered paths.

        By default this method returns all of the paths provided. To create
        a filtered `DirectoryTree` inherit from it and implement your own
        version of this method.
        """

        if (path_filter := self.path_filter) is not None:
            for path in paths:
                if not path_filter.match(path):
                    yield path
        else:
            yield from paths

    @work
    async def action_refresh(self) -> None:
        await self.reload()
        self.notify("Project directory has been refreshed", title="Directory Tree")
