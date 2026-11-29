"""Helpers shared by the UI tests and tools/ui_shots.py."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from textual.binding import Binding
from textual.dom import DOMNode

import toad
from toad import paths
from toad.acp.agent import Agent as ACPAgent
from toad.answer import Answer
from toad.app import ToadApp
from toad.directory_watcher import DirectoryWatcher
from toad.settings_schema import SCHEMA
from toad.shell import Shell
from toad.widgets.command_pane import CommandPane

LAUNCHER_AGENTS = [
    "claude.com",
    "openai.com",
    "antigravity.google",
    "grok.x.ai",
    "opencode.ai",
]

PERMISSION_OPTIONS = [
    Answer("Allow", "allow", "allow_once"),
    Answer("Always allow", "always", "allow_always"),
    Answer("Reject", "reject", "reject_once"),
    Answer("Always reject", "never", "reject_always"),
]

PERMISSION_DIFF = (
    "src/upload.py",
    "src/upload.py",
    "def upload():\n    send_once()\n",
    "def upload():\n    for attempt in range(3):\n        send_again()\n",
)


@dataclass
class SideEffects:
    """What the app tried to do outside its own process."""

    executed: list[str] = field(default_factory=list)
    """Commands given to a command pane (installers)."""
    opened: list[str] = field(default_factory=list)
    """URLs given to the browser."""
    refused: list[str] = field(default_factory=list)
    """Subprocesses that no stub expected."""


def stub_side_effects(setattr: Callable[[object, str, Any], None]) -> SideEffects:
    """Disable the network, desktop, shell, and agent side effects of running Toad."""
    effects = SideEffects()

    async def no_agent(self, message_target=None) -> None:
        return None

    async def refuse(command, *args, **kwargs):
        effects.refused.append(str(command))
        raise RuntimeError(f"Refused to run {command!r}")

    def execute(self, command: str, *, final: bool = True):
        effects.executed.append(command)
        return asyncio.create_task(asyncio.sleep(0))

    def open_url(*args, **kwargs) -> bool:
        effects.opened.append(str(args[-1]))
        return True

    for method in (
        "capture_event",
        "run_version_check",
        "set_process_title",
        "system_notify",
        "copy_to_clipboard",
    ):
        setattr(ToadApp, method, lambda *args, **kwargs: None)
    setattr(ToadApp, "open_url", open_url)
    setattr(webbrowser, "open", lambda url, *args, **kwargs: open_url(url))
    setattr(Shell, "start", lambda self: self._ready_event.set())
    setattr(ACPAgent, "start", no_agent)
    setattr(CommandPane, "execute", execute)
    setattr(DirectoryWatcher, "start", lambda self: None)
    # Every process Toad starts goes through asyncio.
    setattr(asyncio, "create_subprocess_shell", refuse)
    setattr(asyncio, "create_subprocess_exec", refuse)
    return effects


def write_settings(
    launcher: list[str] | None = None, theme: str = "tokyo-night", **groups: Any
) -> None:
    """Write settings to the (isolated) config directory."""
    agents = LAUNCHER_AGENTS if launcher is None else launcher
    settings = {
        "ui": {"theme": theme, **groups.pop("ui", {})},
        "launcher": {"agents": "\n".join(agents)},
        "statistics": {"allow_collect": False},
        "anon_id": "00000000-0000-0000-0000-000000000000",
        **groups,
    }
    (paths.get_config() / "toad.json").write_text(json.dumps(settings), "utf-8")


def make_app(
    project: Path, *, mode: str | None = "store", agent=None, **settings: Any
) -> ToadApp:
    project.mkdir(parents=True, exist_ok=True)
    write_settings(**settings)
    return ToadApp(agent, project_dir=str(project), mode=mode)


async def wait_for(pilot, condition, timeout: float = 5.0) -> None:
    """Pause until a condition holds."""
    elapsed = 0.0
    while not condition():
        assert elapsed < timeout, "timed out waiting for the UI"
        await pilot.pause(0.05)
        elapsed += 0.05


async def wait_for_agents(pilot) -> None:
    from toad.widgets.grid_select import GridSelect

    screen = pilot.app.screen
    await wait_for(
        pilot,
        lambda: len(screen.query(GridSelect)) >= 3 and screen.focused is not None,
    )
    await pilot.pause()


def iter_ui_classes() -> Iterator[type[DOMNode]]:
    """Every app, screen, and widget class defined by Toad."""
    # screens/ and widgets/ are namespace packages, which pkgutil skips.
    root = Path(toad.__file__).parent
    for path in sorted(root.rglob("*.py")):
        if path.name == "__main__.py":
            continue
        parts = path.relative_to(root.parent).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        module = importlib.import_module(name)
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == name and issubclass(cls, DOMNode):
                yield cls


def collect_bindings() -> dict[str, list[list[Any]]]:
    """Bindings per class, without `show`, which may change."""
    bindings: dict[str, list[list[Any]]] = {}
    for cls in iter_ui_classes():
        declared = cls.__dict__.get("BINDINGS")
        if not declared:
            continue
        bindings[f"{cls.__module__}.{cls.__qualname__}"] = [
            [binding.key, binding.action, binding.priority, binding.system]
            for binding in Binding.make_bindings(declared)
        ]
    return dict(sorted(bindings.items()))


def collect_settings(schema: Any = SCHEMA, prefix: str = "") -> dict[str, Any]:
    """Setting keys with type and default."""
    settings: dict[str, Any] = {}
    for item in schema:
        key = f"{prefix}{item['key']}"
        settings[key] = [item["type"], item.get("default")]
        settings.update(collect_settings(item.get("fields", []), f"{key}."))
    return settings


def editable_settings(schema: Any = SCHEMA, prefix: str = "") -> set[str]:
    """Keys of every setting the settings screen must offer."""
    keys: set[str] = set()
    for item in schema:
        if not item.get("editable", True):
            continue
        key = f"{prefix}{item['key']}"
        if item["type"] == "object":
            keys |= editable_settings(item["fields"], f"{key}.")
        else:
            keys.add(key)
    return keys


def collect_contract() -> dict[str, Any]:
    return {"bindings": collect_bindings(), "settings": collect_settings()}


CONTRACT_PATH = Path(__file__).with_name("ui_contract.json")


if __name__ == "__main__":
    # Regenerate only for an intended change, and call it out in the PR.
    lines = []
    for section, entries in collect_contract().items():
        rows = ",\n".join(
            f"  {json.dumps(key)}: {json.dumps(value)}" for key, value in entries.items()
        )
        lines.append(f" {json.dumps(section)}: {{\n{rows}\n }}")
    CONTRACT_PATH.write_text("{\n" + ",\n".join(lines) + "\n}\n", "utf-8")
