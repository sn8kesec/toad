"""Save SVG screenshots of every screen, for before and after comparison.

Runs in a temporary profile and project, with usage collection, version checks,
shells, and agents disabled.

    uv run python tools/ui_shots.py OUTPUT_DIR [--theme NAME ...]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

SIZES = [(140, 44), (100, 30), (80, 24)]
THEMES = ["tokyo-night", "dracula", "textual-light", "solarized-light"]


async def shoot(output: Path, project: Path, theme: str, size: tuple[int, int]) -> None:
    from textual.content import Content

    from toad.agents import read_agents
    from toad.screens.action_modal import ActionModal
    from toad.screens.agent_modal import AgentModal
    from toad.screens.command_edit_modal import CommandEditModal
    from toad.screens.permissions import PermissionsScreen
    from toad.screens.session_resume_modal import SessionResumeModal
    from toad.widgets.agent_response import AgentResponse
    from toad.widgets.agent_thought import AgentThought
    from toad.widgets.plan import Plan
    from toad.widgets.question import Ask
    from toad.widgets.tool_call import ToolCall
    from toad.widgets.user_input import UserInput
    from ui_support import (
        PERMISSION_DIFF,
        PERMISSION_OPTIONS,
        make_app,
        wait_for_agents,
    )

    random.seed(0)
    prefix = f"{theme}-{size[0]}x{size[1]}"
    app = make_app(project, theme=theme)
    async with app.run_test(size=size) as pilot:

        async def save(name: str) -> None:
            await pilot.pause(0.6)
            app.save_screenshot(str(output / f"{prefix}-{name}.svg"))

        await wait_for_agents(pilot)
        await save("home")
        agent = (await read_agents())["claude.com"]
        for name, screen in (
            ("agent", AgentModal(agent)),
            ("command", CommandEditModal("npm install -g example")),
            (
                "action",
                ActionModal("install", "example", "Install", "echo done"),
            ),
            ("permissions", PermissionsScreen(PERMISSION_OPTIONS, [PERMISSION_DIFF])),
            ("resume", SessionResumeModal()),
            ("settings", "settings"),
            ("sessions-empty", "sessions"),
        ):
            app.push_screen(screen)
            await save(name)
            app.pop_screen()
            await pilot.pause()

        await app.new_session_screen(app.get_main_screen)
        await pilot.pause()
        conversation = app.screen.conversation
        await save("conversation-empty")
        await conversation.post(UserInput("Add retry logic to the upload worker"))
        await conversation.post(AgentThought("Checking how failures propagate."))
        for index, status in enumerate(("completed", "pending", "failed")):
            call = {
                "sessionUpdate": "tool_call",
                "toolCallId": f"call-{index}",
                "title": f"Read src/{status}.py",
                "kind": "read",
                "status": status,
                "content": [],
            }
            await conversation.post(ToolCall(call, id=f"call-{index}"))
        await conversation.post(
            AgentResponse("I added backoff.\n\n```python\nupload()\n```\n\n- 3 attempts")
        )
        app.screen.query_one("SideBar Plan", Plan).entries = [
            Plan.Entry(Content("Read worker"), "medium", "completed"),
            Plan.Entry(Content("Add backoff"), "medium", "in_progress"),
            Plan.Entry(Content("Write tests"), "medium", "pending"),
        ]
        await save("conversation")
        conversation.prompt.ask(Ask("Run the tests?", PERMISSION_OPTIONS))
        await save("conversation-ask")
        app.terminal_alert(False)
        app.push_screen("sessions")
        await save("sessions")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--theme", nargs="+", default=THEMES)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        # A temporary home makes the project render as ~/project.
        root = os.environ["HOME"] = str(Path(temporary).resolve())
        for name in ("CONFIG", "DATA", "STATE", "CACHE"):
            os.environ[f"XDG_{name}_HOME"] = str(Path(root) / name.lower())
        from toad.screens import agent_modal
        from ui_support import stub_side_effects

        stub_side_effects(setattr)
        # Keep captures independent of the tools installed on this machine.
        agent_modal._is_acp_installed = lambda agent: True
        project = Path(root) / "project"
        (project / "src").mkdir(parents=True)
        (project / "src" / "main.py").write_text("x = 1\n")
        for theme in args.theme:
            for size in SIZES:
                asyncio.run(shoot(args.output, project, theme, size))


if __name__ == "__main__":
    main()
