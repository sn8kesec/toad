"""The agent's options: model, effort, mode, and others."""

from __future__ import annotations

import asyncio

import pytest

from toad.acp import messages as acp_messages
from toad.acp.agent import Agent
from toad.acp.api import API
from toad.agent_options import AgentOption, parse_modes, parse_options
from toad.widgets.option_picker import OptionPicker

from test_ui_approval_safety import Target, make_agent
from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from test_ui_prompt_keys import FakeAgent, with_agent
from ui_support import make_app, wait_for


def select(id: str, current: str, *values: str, **fields) -> dict:
    return {
        "id": id,
        "name": id.title(),
        "type": "select",
        "currentValue": current,
        "options": [
            {"value": value, "name": value.title(), "description": f"About {value}"}
            for value in values
        ],
        **fields,
    }


MODEL = select("model", "opus", "opus", "sonnet", category="model")
EFFORT = select("effort", "high", "low", "high", category="thought_level")
MODE = select("mode", "manual", "manual", "bypass", category="mode")
OTHER = select("agent", "default", "default", "reviewer")
ALL = [MODEL, EFFORT, OTHER, MODE]
MODES = {
    "currentModeId": "ask",
    "availableModes": [{"id": "ask", "name": "Ask"}, {"id": "code", "name": "Code"}],
}


# --- Parsing ----------------------------------------------------------------------


def test_options_keep_the_order_of_the_agent():
    options = parse_options(ALL)
    assert [option.id for option in options] == ["model", "effort", "agent", "mode"]
    assert options[0].current_value.name == "Opus"
    assert options[2].category == ""


def test_grouped_values():
    option = select("model", "b", category="model")
    option["options"] = [
        {"group": "g1", "name": "First", "options": [{"value": "a", "name": "A"}]},
        {"group": "g2", "options": [{"value": "b", "name": "B"}, {"value": "c"}]},
        {"value": "d", "name": "D"},
    ]
    (parsed,) = parse_options([option])
    assert [(value.value, value.group) for value in parsed.values] == [
        ("a", "First"),
        ("b", "g2"),
        ("c", "g2"),
        ("d", ""),
    ]
    assert parsed.values[2].name == "c"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "text",
        {},
        {"id": "x"},
        {"id": 1, "currentValue": "a", "options": [{"value": "a"}]},
        select("x", "a"),
        {**select("x", "a", "a"), "options": "a"},
        {**select("x", "a", "a"), "type": "boolean", "currentValue": True},
        {**select("x", "a", "a"), "type": "slider"},
    ],
)
def test_an_option_that_is_not_known_does_not_lose_the_others(bad):
    assert [option.id for option in parse_options([bad, MODEL])] == ["model"]


@pytest.mark.parametrize("data", [None, "text", {}, 1])
def test_data_with_no_list_of_options(data):
    assert parse_options(data) is None
    assert parse_modes(data) is None


def test_text_is_a_single_line():
    option = select("x", "a\nb", "a\nb", name="two\nlines", description="\x1b[1mbold")
    (parsed,) = parse_options([option])
    texts = [parsed.name, parsed.description, *(v.name for v in parsed.values)]
    assert not any("\n" in text or "\x1b" in text for text in texts)
    # The value is sent back as it came
    assert parsed.current == parsed.values[0].value == "a\nb"


def test_current_value_that_is_not_listed():
    (option,) = parse_options([{**MODEL, "currentValue": "gone"}])
    assert option.current_value.name == "gone"


# --- The agent --------------------------------------------------------------------


class Recorder(Target):
    def __init__(self) -> None:
        super().__init__()
        self.options: list[list[AgentOption]] = []

    def post_message(self, message) -> bool:
        if isinstance(message, acp_messages.SetOptions):
            self.options.append(message.options)
        return True


def currents(agent: Agent) -> dict[str, str]:
    return {option.id: option.current for option in agent.options}


def update(agent: Agent, **fields) -> None:
    async def run():
        return await agent.server.call(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": "s", "update": fields},
            }
        )

    assert asyncio.run(run()) is None


def test_mode_option_replaces_modes(tmp_path):
    agent = make_agent(tmp_path, target := Recorder())
    agent._set_session_options({"configOptions": ALL, "modes": MODES})
    assert currents(agent)["mode"] == "manual" and len(agent.options) == 4
    assert target.options == [agent.options]
    # The same change sent the older way is not for this option
    update(agent, sessionUpdate="current_mode_update", currentModeId="code")
    assert currents(agent)["mode"] == "manual"


@pytest.mark.parametrize("config", [None, [], [MODEL]])
def test_modes_are_kept_for_an_agent_with_no_mode_option(tmp_path, config):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"configOptions": config, "modes": MODES})
    assert currents(agent)["mode"] == "ask"
    update(agent, sessionUpdate="current_mode_update", currentModeId="code")
    assert currents(agent)["mode"] == "code"
    update(agent, sessionUpdate="config_option_update", configOptions=[MODEL])
    assert currents(agent) == {"model": "opus", "mode": "code"}


def test_notification_replaces_the_options(tmp_path):
    agent = make_agent(tmp_path, target := Recorder())
    agent._set_session_options({"configOptions": ALL})
    update(
        agent,
        sessionUpdate="config_option_update",
        configOptions=[{**MODEL, "currentValue": "sonnet"}, {"type": "unknown"}, MODE],
    )
    assert currents(agent) == {"model": "sonnet", "mode": "manual"}
    assert target.options[-1] == agent.options


def answer_call(agent: Agent, value: str, result=None, error=None):
    """Set the first option, with the given answer."""

    sent: list[dict] = []

    async def run():
        agent.session_id = "s"

        def send(request) -> None:
            body = request.body
            sent.append(body)
            response = {"jsonrpc": "2.0", "id": body["id"]}
            response |= {"error": error} if error else {"result": result}
            asyncio.get_running_loop().call_soon(API.process_response, response)

        agent.send = send
        return await asyncio.wait_for(agent.set_option(agent.options[0], value), 5)

    return asyncio.run(run()), sent


def test_set_option_replaces_the_options(tmp_path):
    """The model changes, and the new model has no effort. No notification follows."""
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"configOptions": ALL})
    changed = [{**MODEL, "currentValue": "sonnet"}, OTHER, MODE]
    error, (body,) = answer_call(agent, "sonnet", {"configOptions": changed})
    assert error is None
    assert body["method"] == "session/set_config_option"
    assert body["params"] == {"sessionId": "s", "configId": "model", "value": "sonnet"}
    assert currents(agent) == {"model": "sonnet", "agent": "default", "mode": "manual"}


def test_failed_set_option_changes_nothing(tmp_path):
    agent = make_agent(tmp_path, target := Recorder())
    agent._set_session_options({"configOptions": ALL})
    before = currents(agent)
    failure = {"code": -32000, "message": "No such model"}
    error, _ = answer_call(agent, "sonnet", error=failure)
    assert error == "No such model"
    failure["data"] = {"details": "Not on your plan"}
    error, _ = answer_call(agent, "sonnet", error=failure)
    assert error == "Not on your plan"
    assert currents(agent) == before and len(target.options) == 1


def test_set_session_mode(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"modes": MODES})
    error, (body,) = answer_call(agent, "code", {})
    assert error is None and body["method"] == "session/set_mode"
    assert body["params"] == {"sessionId": "s", "modeId": "code"}
    assert currents(agent) == {"mode": "code"}


# --- The screen -------------------------------------------------------------------


class OptionAgent(FakeAgent):
    def __init__(self, conversation) -> None:
        super().__init__()
        self.conversation = conversation
        self.sets: list[tuple[str, str]] = []
        self.error: str | None = None

    async def set_option(self, option: AgentOption, value: str) -> str | None:
        self.sets.append((option.id, value))
        return self.error


async def with_options(pilot, items=ALL):
    conversation, _ = await with_agent(pilot)
    conversation.agent = agent = OptionAgent(conversation)
    conversation.post_message(acp_messages.SetOptions(parse_options(items)))
    await wait_for(pilot, lambda: len(conversation.agent_options) == len(items))
    await pilot.pause(0.2)
    return conversation, agent, conversation.prompt.option_picker


def rows(picker: OptionPicker) -> list[str]:
    return [
        "".join(segment.text for segment in strip).strip()
        for strip in (
            picker.render_line(line) for line in range(picker.size.height)
        )
    ]


def test_picker_lists_every_option_then_its_values(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        await pilot.press("ctrl+o")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.pause(0.2)
        assert [row.split()[0] for row in rows(picker)] == [
            "Model",
            "Effort",
            "Agent",
            "Mode",
        ]
        await pilot.press("down", "down", "down", "enter")
        await wait_for(pilot, lambda: picker.option_id == "mode")
        await pilot.pause(0.2)
        assert rows(picker)[0].startswith("✓ Manual")
        # Back to the list, then out
        await pilot.press("escape")
        await wait_for(pilot, lambda: picker.option_id is None)
        assert picker.highlighted == 3 and picker.has_focus
        await pilot.press("escape")
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        assert agent.sets == [] and conversation.prompt.text == ""
        assert conversation.prompt.prompt_text_area.suggestion == ""

    drive(make_app(project, mode=None), steps)


def test_picker_sets_a_value(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        await pilot.press("ctrl+o", "enter")
        await wait_for(pilot, lambda: picker.option_id == "model")
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: agent.sets == [("model", "sonnet")])
        await wait_for(pilot, lambda: conversation.prompt.prompt_text_area.has_focus)
        # The value on display is the agent's
        info = conversation.query_one("#model-info")
        assert info.option.current == "opus"
        changed = [{**MODEL, "currentValue": "sonnet"}, *ALL[1:]]
        conversation.post_message(acp_messages.SetOptions(parse_options(changed)))
        await wait_for(pilot, lambda: "Sonnet" in screen_text(pilot.app))
        # The value that is set already is not sent again
        await pilot.press("ctrl+o", "enter")
        await wait_for(pilot, lambda: picker.option_id == "model")
        await pilot.press("enter")
        await wait_for(pilot, lambda: not picker.has_focus)
        assert agent.sets == [("model", "sonnet")]

    drive(make_app(project, mode=None), steps)


def test_failed_set_is_shown(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        agent.error = "Not on [bold]your plan"
        picker.open("model")
        await wait_for(pilot, lambda: picker.has_focus)
        notices: list[tuple[str, bool]] = []
        pilot.app.notify = lambda message, *, markup=True, **kwargs: notices.append(
            (message, markup)
        )
        await pilot.press("down", "enter")
        # Text from the agent is shown as it is
        await wait_for(pilot, lambda: notices == [("Not on [bold]your plan", False)])
        assert conversation.query_one("#model-info").option.current == "opus"

    drive(make_app(project, mode=None), steps)


def test_agent_with_modes_only_lists_them_at_once(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [MODE])
        await pilot.press("ctrl+o")
        await wait_for(pilot, lambda: picker.has_focus)
        assert picker.option_id == "mode"
        await pilot.press("escape")
        await wait_for(pilot, lambda: not picker.has_focus)
        await pilot.click("#mode-info")
        await wait_for(pilot, lambda: picker.has_focus and picker.option_id == "mode")

    drive(make_app(project, mode=None), steps)


def test_group_headings_are_not_selected(project):
    option = select("model", "gone", category="model")
    option["options"] = [
        {"group": "g", "name": "Latest", "options": [{"value": "a", "name": "A"}]},
        {"group": "h", "name": "Older", "options": [{"value": "b", "name": "B"}]},
    ]

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [option, MODE])
        picker.open("model")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.pause(0.2)
        assert rows(picker) == ["Latest", "A", "Older", "B"]
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: agent.sets == [("model", "b")])

    drive(make_app(project, mode=None), steps)


def test_options_change_while_the_picker_is_open(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        picker.open("effort")
        await wait_for(pilot, lambda: picker.has_focus)
        # The new model has no effort
        conversation.post_message(acp_messages.SetOptions(parse_options([MODEL, MODE])))
        await wait_for(pilot, lambda: picker.option_id is None)
        await pilot.press("enter")
        await wait_for(pilot, lambda: picker.option_id == "model")
        assert agent.sets == []

    drive(make_app(project, mode=None), steps)


def test_no_options_no_picker(project):
    async def steps(pilot) -> None:
        conversation, agent = await with_agent(pilot)
        assert conversation.check_action("options", ()) is False
        for id in ("model-info", "effort-info", "mode-info"):
            assert not conversation.query_one(f"#{id}").display

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize(
    "width, expected",
    [
        (140, ["Fake", "Opus", "High", "project", "42.1K", "Manual"]),
        (44, ["Fake", "Opus", "High", "42.1K", "Manual"]),
        (36, ["Fake", "Opus", "42.1K", "Manual"]),
        (30, ["Fake", "Opus", "Manual"]),
        (22, ["Fake", "Manual"]),
    ],
)
def test_info_row_drops_fields_in_order(project, width, expected):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        pilot.app.settings.set("sidebar.hide", True)
        conversation.agent_info = "Fake"
        conversation.status = "42.1K (4%)"
        await pilot.pause(0.5)
        row = conversation.prompt.query_one("#info-container")
        y = row.region.y
        text = screen_text(pilot.app).splitlines()[y]
        fields = ["Fake", "Opus", "High", "project", "42.1K", "Manual"]
        assert [field for field in fields if field in text] == expected, text

    drive(make_app(project, mode=None), steps, (width, 30))


def test_default_model_is_shown_by_its_description(project):
    model = select("model", "default", "default", "opus", category="model")
    model["options"][0] |= {"name": "Default (recommended)", "description": "Opus 5.5"}

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [model, MODE])
        info = conversation.query_one("#model-info")
        assert str(info.content) == "Opus 5.5"
        model["options"][0]["description"] = "A model chosen for you by the agent"
        conversation.post_message(acp_messages.SetOptions(parse_options([model, MODE])))
        await wait_for(pilot, lambda: str(info.content) == "Default (recommended)")

    drive(make_app(project, mode=None), steps)


def test_palette_lists_the_options(project):
    from toad.screens.main import OptionProvider

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        provider = OptionProvider(pilot.app.screen)
        names = [name async for name in aiter_names(provider)]
        assert names == ["Manual", "Bypass"]
        hits = [hit async for hit in provider.search("sonnet")]
        assert len(hits) == 1
        await hits[0].command()
        assert agent.sets == [("model", "sonnet")]

    async def aiter_names(provider):
        async for hit in provider.discover():
            yield str(hit.display)

    drive(make_app(project, mode=None), steps)
