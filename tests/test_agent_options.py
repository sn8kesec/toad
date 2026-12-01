"""The agent's options: model, effort, mode, and others."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from textual.content import Content

from toad.acp import messages as acp_messages
from toad.acp.agent import Agent
from toad.acp.api import API
from toad.agent_options import (
    AgentOption,
    OptionError,
    find_option,
    parse_modes,
    parse_options,
)
from toad.visuals.columns import Columns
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
    assert options[2].category == "agent"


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
        select("session/set_mode", "a", "a"),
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
    return {
        "mode" if option.is_session_mode else option.id: option.current
        for option in agent.options
    }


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


def test_config_option_named_mode_is_the_mode(tmp_path):
    """The category is optional."""
    mode = {key: value for key, value in MODE.items() if key != "category"}
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"configOptions": [mode], "modes": MODES})
    (option,) = agent.options
    assert option.id == option.category == "mode" and not option.is_session_mode


def test_config_option_of_another_category_is_not_the_mode(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    mode = {**MODE, "category": "other"}
    agent._set_session_options({"configOptions": [mode], "modes": MODES})
    assert [option.is_session_mode for option in agent.options] == [False, True]
    assert find_option(agent.options, "mode") == agent.options[1]
    assert len({option.id for option in agent.options}) == 2


def test_response_with_no_options_keeps_an_earlier_update(tmp_path):
    for response, expected in (
        ({}, ["model"]),
        ({"configOptions": None}, ["model"]),
        ({"configOptions": []}, []),
    ):
        agent = make_agent(tmp_path, Recorder())
        update(agent, sessionUpdate="config_option_update", configOptions=[MODEL])
        agent._set_session_options(response)
        assert [option.id for option in agent.options] == expected


def held_call(agent: Agent, *lines: dict):
    """Set the first option. The agent sends updates around its answer, in order."""

    async def run():
        agent.session_id = "s"
        server_tasks = []

        def send(request) -> None:
            call_id = request.body["id"]

            async def reader() -> None:
                # As the agent's output is read: an answer, or a task for a request
                for line in lines:
                    if "result" in line:
                        API.process_response({"jsonrpc": "2.0", "id": call_id, **line})
                        continue
                    params = {"sessionId": "s", "update": line}
                    server_tasks.append(
                        asyncio.create_task(
                            agent.server.call(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "session/update",
                                    "params": params,
                                }
                            )
                        )
                    )
                    await asyncio.sleep(0)

            server_tasks.append(asyncio.create_task(reader()))

        agent.send = send
        await asyncio.wait_for(agent.set_option(agent.options[0], "sonnet"), 5)
        await asyncio.gather(*server_tasks)

    asyncio.run(run())


def config_update(current: str) -> dict:
    return {
        "sessionUpdate": "config_option_update",
        "configOptions": [{**MODEL, "currentValue": current}],
    }


def test_the_last_message_of_the_agent_wins(tmp_path):
    result = {"result": {"configOptions": [{**MODEL, "currentValue": "sonnet"}]}}
    for lines, expected in (
        ([config_update("opus"), result], "sonnet"),
        ([result, config_update("opus")], "opus"),
    ):
        agent = make_agent(tmp_path, Recorder())
        agent._set_session_options({"configOptions": [MODEL]})
        held_call(agent, *lines)
        assert currents(agent) == {"model": expected}


def test_mode_update_during_a_set_is_kept(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"modes": MODES})
    update_mode = {"sessionUpdate": "current_mode_update", "currentModeId": "ask"}
    held_call(agent, update_mode, {"result": {}})
    assert currents(agent) == {"mode": "ask"}


def test_update_of_other_options_during_a_set_of_the_mode(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"modes": MODES})
    held_call(agent, config_update("opus"), {"result": {}})
    assert currents(agent) == {"model": "opus", "mode": "sonnet"}


def test_option_that_is_gone_after_a_set(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"configOptions": [MODEL]})
    with pytest.raises(OptionError, match="Model is not confirmed"):
        answer_call(agent, "sonnet", {"configOptions": []})
    assert agent.options == []


def test_options_are_set_one_at_a_time(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"configOptions": [MODEL]})
    sent: list[str] = []

    async def run() -> None:
        agent.session_id = "s"

        def send(request) -> None:
            body = request.body
            sent.append(body["params"]["value"])
            options = [{**MODEL, "currentValue": body["params"]["value"]}]
            asyncio.get_running_loop().call_later(
                0.05,
                API.process_response,
                {"jsonrpc": "2.0", "id": body["id"], "result": {"configOptions": options}},
            )

        agent.send = send
        tasks = [
            asyncio.create_task(agent.set_option(agent.options[0], value))
            for value in ("sonnet", "opus")
        ]
        await asyncio.sleep(0.02)
        assert sent == ["sonnet"]
        await asyncio.gather(*tasks)

    asyncio.run(run())
    assert sent == ["sonnet", "opus"] and currents(agent) == {"model": "opus"}


def test_new_session_sets_options_before_it_waits(tmp_path, monkeypatch):
    """An update may follow the response while the session is stored."""
    agent = make_agent(tmp_path, Recorder())
    agent.agent_capabilities = {"loadSession": True}
    agent._agent_data["identity"] = "fake"

    class Database:
        async def session_new(self, *args, **kwargs) -> int:
            assert currents(agent) == {"model": "opus"}
            agent._replace_config_options([{**MODEL, "currentValue": "sonnet"}])
            return 1

    monkeypatch.setattr("toad.acp.agent.DB", Database)

    async def run() -> None:
        def send(request) -> None:
            result = {"sessionId": "s", "configOptions": [MODEL]}
            asyncio.get_running_loop().call_soon(
                API.process_response,
                {"jsonrpc": "2.0", "id": request.body["id"], "result": result},
            )

        agent.send = send
        await agent.acp_new_session()

    asyncio.run(run())
    assert currents(agent) == {"model": "sonnet"}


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
    option, (body,) = answer_call(agent, "sonnet", {"configOptions": changed})
    assert option == agent.options[0] and option.current == "sonnet"
    assert body["method"] == "session/set_config_option"
    assert body["params"] == {"sessionId": "s", "configId": "model", "value": "sonnet"}
    assert currents(agent) == {"model": "sonnet", "agent": "default", "mode": "manual"}


def test_failed_set_option_changes_nothing(tmp_path):
    agent = make_agent(tmp_path, target := Recorder())
    agent._set_session_options({"configOptions": ALL})
    before = currents(agent)
    failure = {"code": -32000, "message": "No such model"}
    for details, expected in (
        (None, "No such model"),
        ("Not on\n\x1b[1myour plan", "Not on [1myour plan"),
        (" ", "No such model"),
    ):
        failure["data"] = {"details": details}
        with pytest.raises(OptionError) as raised:
            answer_call(agent, "sonnet", error=failure)
        assert str(raised.value) == expected
    # An answer with no options is not a success
    for result in (None, {}, {"configOptions": "text"}):
        with pytest.raises(OptionError, match="did not confirm"):
            answer_call(agent, "sonnet", result)
    assert currents(agent) == before and len(target.options) == 1


def test_set_session_mode(tmp_path):
    agent = make_agent(tmp_path, Recorder())
    agent._set_session_options({"modes": MODES})
    option, (body,) = answer_call(agent, "code", {})
    assert option.current == "code" and body["method"] == "session/set_mode"
    assert body["params"] == {"sessionId": "s", "modeId": "code"}
    assert currents(agent) == {"mode": "code"}


# --- The screen -------------------------------------------------------------------


class OptionAgent(FakeAgent):
    def __init__(self, conversation) -> None:
        super().__init__()
        self.conversation = conversation
        self.sets: list[tuple[str, str]] = []
        self.error: str | None = None

    async def set_option(self, option: AgentOption, value: str) -> AgentOption:
        self.sets.append((option.id, value))
        if self.error is not None:
            raise OptionError(self.error)
        return replace(option, current=value)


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


def test_message_names_the_new_value(project, tmp_path):
    """With the agent and the conversation, whose messages are queued."""

    async def steps(pilot) -> None:
        conversation, _ = await with_agent(pilot)
        agent = make_agent(tmp_path, conversation)
        conversation.agent = agent
        agent.session_id = "s"
        agent._set_session_options({"configOptions": ALL})
        await wait_for(pilot, lambda: len(conversation.agent_options) == 4)

        def send(request) -> None:
            body = request.body
            options = [{**MODEL, "currentValue": body["params"]["value"]}, *ALL[1:]]
            asyncio.get_running_loop().call_soon(
                API.process_response,
                {"jsonrpc": "2.0", "id": body["id"], "result": {"configOptions": options}},
            )

        agent.send = send
        picker = conversation.prompt.option_picker
        picker.open("model")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: "Model is now Sonnet" in screen_text(pilot.app))
        assert conversation.agent_options[0].current == "sonnet"

    drive(make_app(project, mode=None), steps)


def test_update_keeps_the_row_the_user_is_on(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        picker.open("mode")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.press("down")
        # Another option changes, and the values of this one are in another order
        mode = {**MODE, "options": MODE["options"][::-1]}
        changed = [{**MODEL, "currentValue": "sonnet"}, EFFORT, OTHER, mode]
        conversation.post_message(acp_messages.SetOptions(parse_options(changed)))
        await wait_for(pilot, lambda: conversation.agent_options[0].current == "sonnet")
        await pilot.pause(0.2)
        await pilot.press("enter")
        await wait_for(pilot, lambda: agent.sets == [("mode", "bypass")])

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize(
    "current, expected", [("c", [("mode", "d")]), ("withdrawn", [("mode", "c")])]
)
def test_highlighted_value_is_withdrawn(project, current, expected):
    async def steps(pilot) -> None:
        mode = select("mode", "c", "a", "b", "c", "d", category="mode")
        conversation, agent, picker = await with_options(pilot, [mode])
        picker.open("mode")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.press("up")
        a, b, c, d = mode["options"]
        changed = {**mode, "currentValue": current, "options": [a, c, d]}
        # A second update finds nothing highlighted, if the first withdrew it
        for option in (changed, {**changed, "name": "Other"}):
            picker.agent_options = parse_options([option])
            assert picker.highlighted == (1 if current == "c" else None)
        # Enter is not a choice of a value the user was not on
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert agent.sets == []
        picker.open("mode")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: agent.sets == expected)

    drive(make_app(project, mode=None), steps)


def test_selection_of_a_row_that_was_replaced_is_ignored(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        picker.open("mode")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.pause(0.2)
        selected = picker.OptionSelected(picker, picker.get_option_at_index(1), 1)
        mode = {**MODE, "options": MODE["options"][::-1]}
        picker.agent_options = parse_options([MODEL, mode])
        picker.on_row_selected(selected)
        await pilot.pause(0.2)
        assert agent.sets == [] and picker.has_focus

    drive(make_app(project, mode=None), steps)


def test_picker_closes_when_there_are_no_options(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        await pilot.press("ctrl+o")
        await wait_for(pilot, lambda: picker.has_focus)
        conversation.post_message(acp_messages.SetOptions([]))
        await wait_for(pilot, lambda: not picker.has_focus)

    drive(make_app(project, mode=None), steps)


def test_picker_opens_with_the_info_bar_hidden(project):
    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        assert not conversation.query_one("#info-container").display
        await pilot.press("ctrl+o")
        await wait_for(pilot, lambda: picker.has_focus)
        await wait_for(pilot, lambda: "Effort" in screen_text(pilot.app))
        container = conversation.prompt.query_one("#prompt-container")
        before = container.region
        await pilot.press("escape")
        await wait_for(pilot, lambda: not picker.has_focus)
        await pilot.pause(0.2)
        # The picker is over the screen, and takes no room
        assert container.region == before

    drive(make_app(project, mode=None, ui={"info-bar": False}), steps)


def test_long_names_leave_room(project):
    long = select("model", "a", "a", category="model", name="N" * 200)
    long["options"][0]["name"] = "V" * 200

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [long, MODE])
        await pilot.press("ctrl+o")
        await wait_for(pilot, lambda: picker.has_focus)
        await pilot.pause(0.2)
        assert "Manual" in rows(picker)[-1]
        assert "V" * 31 not in "".join(rows(picker))

    drive(make_app(project, mode=None), steps)


@pytest.mark.parametrize("width", [1, 10, 25, 80])
def test_columns_are_drawn_at_the_given_width(width):
    columns = Columns("auto", "auto", "flex")
    columns.add_row("a" * 12, "b" * 12, "a description")
    columns.add_row("a", "b", "")
    for row in range(2):
        for strip in columns.render(row, width):
            assert sum(segment.cell_length for segment in strip) == width


@pytest.mark.parametrize("width, height", [(40, 5), (120, 2)])
def test_rows_wider_than_the_picker(project, width, height):
    """The list of options can be wider than the values that were listed."""
    model = select("model", "a", "a", category="model")
    model["options"] = [{"value": "a", "name": "Opus 5 with a long context"}]
    model["description"] = "AI model to use"
    effort = select("effort", "b", "b")
    effort["options"] = [{"value": value, "name": value} for value in "abc"]

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [model, effort])

        async def open_values() -> None:
            await wait_for(pilot, lambda: picker.has_focus)
            await pilot.pause(0.2)
            assert len(rows(picker)) == height
            await pilot.press("down", "enter")
            await wait_for(pilot, lambda: picker.option_id == "effort")
            await pilot.pause(0.2)

        # Back to the options
        await pilot.press("ctrl+o")
        await open_values()
        await pilot.press("escape")
        await wait_for(pilot, lambda: picker.option_id is None)
        await pilot.pause(0.2)
        assert len(rows(picker)) == height
        await pilot.press("escape")
        await wait_for(pilot, lambda: not picker.has_focus)
        # Out with a value
        await pilot.press("ctrl+o")
        await open_values()
        await pilot.press("down", "enter")
        await wait_for(pilot, lambda: agent.sets == [("effort", "c")])

    drive(make_app(project, mode=None), steps, size=(width, 40))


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


@pytest.mark.parametrize("hidden", ["status-line", "agent-title"])
def test_hidden_field_takes_no_room(project, hidden):
    """There is room for the effort when a field that was before it is hidden."""

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot)
        pilot.app.settings.set("sidebar.hide", True)
        conversation.agent_info = "Fake agent"
        conversation.status = "42.1K (4%)"
        effort = conversation.query_one("#effort-info")
        await wait_for(pilot, lambda: not effort.display)
        pilot.app.settings.set(f"ui.{hidden}", False)
        await wait_for(pilot, lambda: effort.display)
        pilot.app.settings.set(f"ui.{hidden}", True)
        await wait_for(pilot, lambda: not effort.display)
        # It stays so
        await pilot.pause(0.5)
        assert not effort.display

    drive(make_app(project, mode=None), steps, (44, 30))


def test_default_model_is_shown_by_its_description(project):
    model = select("model", "default", "default", "opus", category="model")
    model["options"][0] |= {"name": "Default (recommended)", "description": "Opus 5.5"}
    model["options"][1]["name"] = "Opus 5.5"

    async def steps(pilot) -> None:
        conversation, agent, picker = await with_options(pilot, [model, MODE])
        info = conversation.query_one("#model-info")
        assert str(info.content) == "Opus 5.5"
        # A short description that is not the name of a model
        model["options"][0]["description"] = "Recommended"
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
        # Text from the agent is not markup
        mode = select("mode", "a", "a", category="mode")
        mode["options"][0] |= {"name": "Plan [/]", "description": "Plan [beta] [/]"}
        pilot.app.screen.conversation.agent_options = parse_options([MODEL, mode])
        assert [name async for name in aiter_names(provider)] == ["Plan [/]"]
        (hit,) = [hit async for hit in provider.search("plan")]
        assert str(hit.match_display) == hit.text == "Plan [/]"
        assert Content.from_markup(hit.help).plain == "Plan [beta] [/]"
        hits = [hit async for hit in provider.search("sonnet")]
        assert len(hits) == 1
        await hits[0].command()
        assert agent.sets == [("model", "sonnet")]

    async def aiter_names(provider):
        async for hit in provider.discover():
            yield str(hit.display)

    drive(make_app(project, mode=None), steps)
