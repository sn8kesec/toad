import asyncio
from unittest.mock import AsyncMock, patch

from textual import events

import toad
from toad.agent_schema import Agent
from toad.app import ToadApp
from toad.screens.action_modal import ActionModal
from toad.screens.agent_modal import AgentModal, _is_acp_installed
from toad.screens.command_edit_modal import CommandEditModal
from toad.settings import Schema, Settings
from toad.settings_schema import SCHEMA


def _make_agent(run_command: dict[str, str]) -> Agent:
    return {
        "identity": "example.test",
        "name": "Example Agent",
        "short_name": "example",
        "url": "https://example.test/",
        "protocol": "acp",
        "type": "coding",
        "author_name": "Example",
        "author_url": "https://example.test/",
        "publisher_name": "Test",
        "publisher_url": "https://example.test/",
        "description": "Test agent",
        "tags": [],
        "help": "# Example",
        "run_command": run_command,
        "actions": {
            "*": {
                "install_acp": {
                    "command": "npm install -g example-acp",
                    "description": "Install ACP adapter",
                }
            }
        },
    }


class _ModalTestApp(ToadApp):
    CSS_PATH = None

    def __init__(self, agent: Agent) -> None:
        super().__init__()
        self._test_settings = Settings(Schema(SCHEMA), {"launcher": {"agents": ""}})
        self._agent = agent

    @property
    def settings(self) -> Settings:
        return self._test_settings

    # Textual calls handlers on every base class, so an override alone does not
    # stop ToadApp from loading real settings and starting a session.
    async def on_load(self, event: events.Load) -> None:
        event.prevent_default()

    async def on_mount(self, event: events.Mount) -> None:
        event.prevent_default()
        self.push_screen(AgentModal(self._agent))


def test_is_acp_installed_uses_os_matrix_and_handles_edge_cases():
    agent = _make_agent({"*": "example-acp", toad.os: ""})
    with patch("toad.screens.agent_modal.shutil.which", return_value="/usr/local/bin/example-acp"):
        # Empty OS-specific override must not fall back to "*".
        assert _is_acp_installed(agent) is False

    wildcard_agent = _make_agent({"*": "example-acp --flag"})
    with patch("toad.screens.agent_modal.shutil.which", return_value="/usr/local/bin/example-acp") as mock_which:
        assert _is_acp_installed(wildcard_agent) is True
        mock_which.assert_called_once_with("example-acp")

    with patch("toad.screens.agent_modal.shutil.which", return_value=None):
        assert _is_acp_installed(wildcard_agent) is False

    assert _is_acp_installed(_make_agent({"*": "'unclosed quote"})) is False
    assert _is_acp_installed(_make_agent({"*": ""})) is False


def test_agent_modal_hides_warning_when_installed():
    agent = _make_agent({"*": "example-acp"})

    async def run() -> None:
        with patch("toad.screens.agent_modal.shutil.which", return_value="/usr/local/bin/example-acp"):
            app = _ModalTestApp(agent)
            async with app.run_test() as pilot:
                await pilot.pause()
                assert len(app.screen.query("#acp-warning")) == 0

    asyncio.run(run())


def test_agent_modal_install_acp_success_removes_warning_and_adds_to_launcher():
    agent = _make_agent({"*": "example-acp"})
    installed = {"value": False}

    def fake_which(_exe: str) -> str | None:
        return "/usr/local/bin/example-acp" if installed["value"] else None

    async def fake_push_screen_wait(screen):
        if isinstance(screen, CommandEditModal):
            return "npm install -g example-acp"
        installed["value"] = True
        return 0

    async def run() -> None:
        with patch("toad.screens.agent_modal.shutil.which", side_effect=fake_which):
            app = _ModalTestApp(agent)
            app.push_screen_wait = AsyncMock(side_effect=fake_push_screen_wait)
            async with app.run_test() as pilot:
                await pilot.pause()
                modal = app.screen
                assert len(modal.query("#acp-warning")) == 1
                assert modal.launcher_checkbox.value is False
                modal.action_select.value = "install_acp"
                await pilot.pause()
                await pilot.click("#run-action")
                await pilot.pause()
                assert len(modal.query("#acp-warning")) == 0
                assert modal.launcher_checkbox.value is True
                assert app.settings.get("launcher.agents", str) == "example.test"

    asyncio.run(run())


def test_agent_modal_install_acp_failure_keeps_warning_and_unchecked_launcher():
    agent = _make_agent({"*": "example-acp"})

    async def fake_push_screen_wait(screen):
        if isinstance(screen, CommandEditModal):
            return "npm install -g example-acp"
        return 1

    async def run() -> None:
        with patch("toad.screens.agent_modal.shutil.which", return_value=None):
            app = _ModalTestApp(agent)
            app.push_screen_wait = AsyncMock(side_effect=fake_push_screen_wait)
            async with app.run_test() as pilot:
                await pilot.pause()
                modal = app.screen
                assert len(modal.query("#acp-warning")) == 1
                assert modal.launcher_checkbox.value is False
                modal.action_select.value = "install_acp"
                await pilot.pause()
                await pilot.click("#run-action")
                await pilot.pause()
                assert any(
                    isinstance(call.args[0], ActionModal)
                    for call in app.push_screen_wait.call_args_list
                )
                assert len(modal.query("#acp-warning")) == 1
                assert modal.launcher_checkbox.value is False

    asyncio.run(run())
