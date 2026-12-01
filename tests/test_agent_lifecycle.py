from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import time
from typing import Any

import psutil  # type: ignore[import-untyped]
import pytest

from toad import constants, jsonrpc
from toad.acp import api
from toad.acp.agent import Agent, MAX_LINE_BYTES
from toad.acp.api import API
from toad.agent import AgentFail, AgentReady
from toad.agent_schema import Agent as AgentData
from toad.shell import Shell, ShellFinished

_REAL_CREATE_SUBPROCESS_SHELL = asyncio.create_subprocess_shell
_REAL_AGENT_START = Agent.start
_REAL_SHELL_START = Shell.start


@dataclass
class _DummyMessageTarget:
    messages: list[Any] = field(default_factory=list)
    notifications: list[tuple[str, str | None, str | None]] = field(
        default_factory=list
    )

    def post_message(self, message: Any) -> bool:
        self.messages.append(message)
        return True

    def call_later(self, callback: Any, *args: Any, **kwargs: Any) -> None:
        pass

    def notify(
        self, message: str, *, title: str | None = None, severity: str | None = None
    ) -> None:
        self.notifications.append((message, title, severity))


def _make_agent(tmp_path: Path, command: str = "true") -> Agent:
    agent_data: AgentData = {
        "identity": "fake.test",
        "name": "Fake",
        "short_name": "fake",
        "url": "https://example.invalid",
        "protocol": "acp",
        "type": "coding",
        "author_name": "Test",
        "author_url": "https://example.invalid",
        "publisher_name": "Test",
        "publisher_url": "https://example.invalid",
        "description": "Fake agent for tests",
        "tags": [],
        "help": "",
        "run_command": {"*": command},
        "actions": {},
    }
    return Agent(tmp_path, agent_data, None)


def test_agent_init_is_loop_free_and_stop_without_start(tmp_path: Path) -> None:
    agent = _make_agent(tmp_path)
    assert agent._pending_calls == {}
    assert agent._stopping is False
    asyncio.run(agent.stop())
    assert agent._stopping is True


def test_send_fails_immediately_when_not_running_or_write_fails(tmp_path: Path) -> None:
    async def run() -> None:
        agent = _make_agent(tmp_path)
        with agent.request():
            call = api.session_new(str(tmp_path), [])
            notif = api.session_cancel("s1", {})

        assert call.id is not None
        assert notif.id is None
        assert await notif.wait() is None

        with pytest.raises(jsonrpc.APIError) as exc_info:
            await call.wait()
        assert isinstance(exc_info.value.data, dict)
        details = exc_info.value.data["details"]
        assert isinstance(details, str)
        assert "[" not in details and "]" not in details
        assert call.id not in agent._pending_calls
        assert call.id not in API._calls

        class _BrokenStdin:
            def is_closing(self) -> bool:
                return False

            def write(self, _data: bytes) -> None:
                raise BrokenPipeError("broken pipe")

        class _FakeProcess:
            returncode = None
            stdin = _BrokenStdin()

        agent._process = _FakeProcess()  # type: ignore[assignment]
        with agent.request():
            call2 = api.session_new(str(tmp_path), [])

        with pytest.raises(jsonrpc.APIError) as exc_info2:
            await call2.wait()
        assert isinstance(exc_info2.value.data, dict)
        details2 = exc_info2.value.data["details"]
        assert isinstance(details2, str)
        assert "[" not in details2 and "]" not in details2
        assert call2.id not in agent._pending_calls
        assert call2.id not in API._calls

    asyncio.run(run())


def test_per_agent_api_isolation_across_concurrent_agents(tmp_path: Path) -> None:
    async def run() -> None:
        class _FakeStdin:
            def is_closing(self) -> bool:
                return False

            def write(self, _data: bytes) -> None:
                pass

        class _FakeProcess:
            returncode = None
            stdin = _FakeStdin()

        agent_a = _make_agent(tmp_path)
        agent_b = _make_agent(tmp_path)
        agent_a._process = _FakeProcess()  # type: ignore[assignment]
        agent_b._process = _FakeProcess()  # type: ignore[assignment]

        with agent_a.request():
            call_a = api.session_new(str(tmp_path), [])
        with agent_b.request():
            call_b = api.session_new(str(tmp_path), [])

        assert call_a.id is not None and call_b.id is not None
        assert not agent_a._owns_response({"id": call_b.id, "result": {}})
        assert agent_b._owns_response({"id": call_b.id, "result": {}})

        agent_a._process = None
        await agent_a.stop()

        with pytest.raises(jsonrpc.APIError):
            await call_a.wait()
        assert call_b.id in agent_b._pending_calls
        assert call_b.id in API._calls

        API.process_response({"id": call_b.id, "result": {"sessionId": "s-b"}})
        assert await call_b.wait() == {"sessionId": "s-b"}

    asyncio.run(run())


def test_read_line_drains_oversized_lines_across_chunks(tmp_path: Path) -> None:
    async def run() -> None:
        agent = _make_agent(tmp_path)
        reader = asyncio.StreamReader(limit=MAX_LINE_BYTES)

        async def feed() -> None:
            # First oversized line (>10 MiB) delivered in 64 KiB chunks
            oversized = b'{"fill":"' + (b"x" * (MAX_LINE_BYTES + 200_000)) + b'"}\n'
            chunk_size = 64 * 1024
            for idx in range(0, len(oversized), chunk_size):
                reader.feed_data(oversized[idx : idx + chunk_size])
                await asyncio.sleep(0)
            reader.feed_data(b'{"id":1,"result":{"stopReason":"end_turn"}}\n')

            # Multi-segment oversized line (>2x MAX_LINE_BYTES) followed by another valid line
            huge = b"y" * (2 * MAX_LINE_BYTES + 50_000) + b"\n"
            for idx in range(0, len(huge), chunk_size):
                reader.feed_data(huge[idx : idx + chunk_size])
                await asyncio.sleep(0)
            reader.feed_data(b'{"id":2,"result":{"ok":true}}\n')
            reader.feed_eof()

        feeder = asyncio.create_task(feed())
        first = await agent._read_line(reader)
        second = await agent._read_line(reader)
        eof_line = await agent._read_line(reader)
        await feeder

        assert first == b'{"id":1,"result":{"stopReason":"end_turn"}}\n'
        assert second == b'{"id":2,"result":{"ok":true}}\n'
        assert eof_line == b""

    asyncio.run(run())


def test_read_line_handles_oversized_line_without_trailing_newline_at_eof(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        agent = _make_agent(tmp_path)
        reader = asyncio.StreamReader(limit=MAX_LINE_BYTES)
        reader.feed_data(b"z" * (MAX_LINE_BYTES + 1024))
        reader.feed_eof()
        assert await agent._read_line(reader) == b""

    asyncio.run(run())


def test_process_method_response_handles_duplicate_cancelled_bool_and_errors() -> None:
    async def run() -> None:
        api = jsonrpc.API()

        @api.method()
        def ping() -> dict[str, Any]:
            raise NotImplementedError

        with api.request():
            c1 = ping()
            c2 = ping()
            c3 = ping()
            c4 = ping()

        assert c1.id == 1

        # Bool IDs must never match integer request IDs
        api.process_response({"id": True, "result": {"wrong": True}})
        assert not c1.future.done()
        assert 1 in api._calls

        # Partial message without result/error must not pop the call
        api.process_response({"id": 1})
        assert 1 in api._calls

        # Duplicate result is idempotent
        api.process_response({"id": c1.id, "result": {"ok": 1}})
        api.process_response({"id": c1.id, "result": {"ok": 2}})
        assert await c1.wait() == {"ok": 1}
        assert c1.id not in api._calls

        # Cancelled future ignores late response without InvalidStateError
        c2.future.cancel()
        api.process_response({"id": c2.id, "result": {"late": True}})
        assert c2.future.cancelled()
        assert c2.id not in api._calls

        # Dict error prefers standard "code", rejects bool code, and deduplicates
        api.process_response(
            {"id": c3.id, "error": {"code": -32001, "message": "bad", "data": {"x": 1}}}
        )
        api.process_response({"id": c3.id, "result": {"late": True}})
        with pytest.raises(jsonrpc.APIError) as exc3:
            await c3.wait()
        assert exc3.value.code == -32001
        assert exc3.value.message == "bad"

        # Non-dict error still fails cleanly instead of hanging
        api.process_response({"id": c4.id, "error": "boom"})
        with pytest.raises(jsonrpc.APIError) as exc4:
            await c4.wait()
        assert exc4.value.code == -1
        assert exc4.value.message == "boom"

    asyncio.run(run())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_agent_stop_kills_sigterm_ignoring_process_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)

    pid_file = tmp_path / "descendant.pid"
    script = (
        "import os, signal, subprocess, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "p = subprocess.Popen(['sleep', '60']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); "
        "time.sleep(60)"
    )
    command = f"exec {shlex.quote(sys.executable)} -c {shlex.quote(script)}"

    async def run() -> None:
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=command)
        await agent.start(target)  # type: ignore[arg-type]

        deadline = asyncio.get_running_loop().time() + 5.0
        while not pid_file.exists() or not pid_file.read_text().strip():
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.05)

        child = psutil.Process(int(pid_file.read_text().strip()))
        with agent.request():
            pending = api.session_new(str(tmp_path), [])

        await agent.stop()

        assert agent._process is None
        with pytest.raises(jsonrpc.APIError):
            await pending.wait()
        assert not any(isinstance(msg, AgentFail) for msg in target.messages)

        end_wait = asyncio.get_running_loop().time() + 3.0
        while child.is_running():
            with suppress(psutil.NoSuchProcess):
                if child.status() == psutil.STATUS_ZOMBIE:
                    break
            assert asyncio.get_running_loop().time() < end_wait
            await asyncio.sleep(0.05)

    try:
        asyncio.run(run())
    finally:
        if pid_file.exists():
            with suppress(ValueError, ProcessLookupError, OSError):
                os.kill(int(pid_file.read_text().strip()), signal.SIGKILL)


def test_shell_run_startup_failure_unblocks_and_closes_fds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    async def run() -> None:
        missing_dir = tmp_path / "does_not_exist"
        target = _DummyMessageTarget()

        def open_fd_count() -> int:
            # Probe current lowest free FD without leaking one
            fd = os.dup(0)
            os.close(fd)
            return fd

        baseline_fd = open_fd_count()
        for _ in range(3):
            shell = Shell(target, str(missing_dir))  # type: ignore[arg-type]
            await shell.run()
            assert shell._ready_event.is_set()
            assert shell.master is None
            assert shell.is_finished is True
            assert any(isinstance(msg, ShellFinished) for msg in target.messages)
            assert any("Unable to start shell" in msg[0] for msg in target.notifications)
            await asyncio.wait_for(shell.send("echo hi", 80, 24), timeout=1.0)
            target.messages.clear()
            target.notifications.clear()

        assert open_fd_count() <= baseline_fd

    asyncio.run(run())


def test_shell_run_cancellation_sets_ready_and_terminates_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )

    class Target(_DummyMessageTarget):
        async def new_terminal(self) -> None:
            # For the echo of the commands that start the shell
            await asyncio.Event().wait()

    async def run() -> None:
        target = Target()
        shell = Shell(target, str(tmp_path), shell=f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(60)'")  # type: ignore[arg-type]
        task = asyncio.create_task(shell.run())
        await asyncio.wait_for(shell.wait_for_ready(), timeout=3.0)
        assert shell._process is not None
        process = shell._process

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert shell.master is None
        assert shell.is_finished is True
        assert shell._ready_event.is_set()
        assert any(isinstance(msg, ShellFinished) for msg in target.messages)
        await asyncio.wait_for(process.wait(), timeout=2.0)
        assert process.returncode is not None

    asyncio.run(run())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_agent_stop_kills_sigterm_trapping_grandchild_when_parent_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)

    pid_file = tmp_path / "grandchild.pid"
    ready_file = tmp_path / "grandchild.ready"
    grandchild_script = tmp_path / "grandchild.py"
    parent_script = tmp_path / "parent.py"
    grandchild_script.write_text(
        f"import pathlib, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path({str(ready_file)!r}).write_text('1'); time.sleep(60)",
        "utf-8",
    )
    parent_script.write_text(
        "import time; time.sleep(60)",
        "utf-8",
    )
    command = (
        f"({shlex.quote(sys.executable)} {shlex.quote(str(grandchild_script))} "
        f"& echo $! > {shlex.quote(str(pid_file))}); "
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(parent_script))}"
    )

    async def run() -> None:
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=command)
        await agent.start(target)  # type: ignore[arg-type]

        deadline = asyncio.get_running_loop().time() + 5.0
        while not (
            ready_file.exists() and pid_file.exists() and pid_file.read_text().strip()
        ):
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.05)

        grandchild_pid = int(pid_file.read_text().strip())
        grandchild = psutil.Process(grandchild_pid)
        assert grandchild.is_running()

        t0 = time.monotonic()
        await agent.stop()
        elapsed = time.monotonic() - t0

        assert 1.5 <= elapsed < 4.0
        assert agent._process is None
        assert not any(isinstance(msg, AgentFail) for msg in target.messages)
        end_wait = asyncio.get_running_loop().time() + 2.0
        while grandchild.is_running():
            with suppress(psutil.NoSuchProcess):
                if grandchild.status() == psutil.STATUS_ZOMBIE:
                    break
            assert asyncio.get_running_loop().time() < end_wait
            await asyncio.sleep(0.05)

    try:
        asyncio.run(run())
    finally:
        if pid_file.exists() and pid_file.read_text().strip():
            with suppress(ValueError, ProcessLookupError, OSError):
                os.kill(int(pid_file.read_text().strip()), signal.SIGKILL)


def test_agent_start_immediate_stop_and_init_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)

    async def run() -> None:
        # 1. Immediate stop right after start() never spawns or posts messages
        marker = tmp_path / "spawned"
        script = tmp_path / "slow.py"
        script.write_text(
            f"import pathlib, time; pathlib.Path({str(marker)!r}).write_text('1'); time.sleep(10)",
            "utf-8",
        )
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
        t0 = time.monotonic()
        await agent.start(target)  # type: ignore[arg-type]
        await agent.stop()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        assert not marker.exists()
        assert not target.messages
        assert agent._process is None

        # 2. Stop while create_subprocess_shell is in flight terminates the new process
        spawned_event = asyncio.Event()
        release_spawn = asyncio.Event()

        async def gated_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            spawned_event.set()
            await release_spawn.wait()
            return await _REAL_CREATE_SUBPROCESS_SHELL(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_shell", gated_spawn)
        target2 = _DummyMessageTarget()
        agent2 = _make_agent(
            tmp_path, command=shlex.join([sys.executable, "-c", "import time; time.sleep(10)"])
        )
        await agent2.start(target2)  # type: ignore[arg-type]
        await asyncio.wait_for(spawned_event.wait(), timeout=2.0)
        stop_task = asyncio.create_task(agent2.stop())
        await asyncio.sleep(0)
        release_spawn.set()
        await asyncio.wait_for(stop_task, timeout=2.0)
        assert agent2._process is None
        assert agent2._task is None
        assert not target2.messages

        # 3. Stop during ACP initialization suppresses AgentFail and AgentReady
        monkeypatch.setattr(
            asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
        )
        monkeypatch.setattr(constants, "ACP_INITIALIZE", True)
        init_started = asyncio.Event()

        async def slow_initialize(self: Agent) -> None:
            init_started.set()
            with self.request():
                call = api.initialize(1, {}, {"name": "t", "title": "t", "version": "1"})
            await call.wait()

        monkeypatch.setattr(Agent, "acp_initialize", slow_initialize)
        target3 = _DummyMessageTarget()
        agent3 = _make_agent(
            tmp_path, command=shlex.join([sys.executable, "-c", "import time; time.sleep(10)"])
        )
        await agent3.start(target3)  # type: ignore[arg-type]
        await asyncio.wait_for(init_started.wait(), timeout=2.0)
        await asyncio.wait_for(agent3.stop(), timeout=2.0)
        assert not any(
            isinstance(msg, (AgentFail, AgentReady)) for msg in target3.messages
        )

    asyncio.run(run())


def test_shell_start_same_tick_prestart_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Shell, "start", _REAL_SHELL_START)

    async def run() -> None:
        target = _DummyMessageTarget()
        shell = Shell(target, str(tmp_path))  # type: ignore[arg-type]
        shell.start()
        assert shell._task is not None
        shell._task.cancel()

        with suppress(asyncio.CancelledError):
            await shell._task

        await asyncio.wait_for(shell.wait_for_ready(), timeout=1.0)
        assert shell.master is None
        assert shell.is_finished is True
        assert shell._ready_event.is_set()
        assert any(isinstance(msg, ShellFinished) for msg in target.messages)
        await asyncio.wait_for(shell.send("echo hi", 80, 24), timeout=1.0)

    asyncio.run(run())


def test_agent_init_failure_posts_fail_and_never_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", True)

    # 1. Process exits during initialization
    async def run_crash() -> None:
        script = tmp_path / "init_crash.py"
        script.write_text("import sys; sys.stderr.write('boom'); sys.exit(1)", "utf-8")
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
        await agent.start(target)  # type: ignore[arg-type]
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=5.0)
        assert agent._task is not None
        await asyncio.wait_for(agent._task, timeout=2.0)

        fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        readies = [msg for msg in target.messages if isinstance(msg, AgentReady)]
        assert len(fails) == 1
        assert not readies

    asyncio.run(run_crash())

    # 2. Agent returns a JSON-RPC error during initialize while staying alive
    async def run_rpc_error() -> None:
        script = tmp_path / "init_rpc_error.py"
        script.write_text(
            "import json, sys\n"
            "req = json.loads(sys.stdin.readline())\n"
            "sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': req['id'], 'error': {'code': -32000, 'message': 'bad init', 'data': {'reason': 'Init rejected', 'details': 'bad token'}}}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n",
            "utf-8",
        )
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
        await agent.start(target)  # type: ignore[arg-type]
        deadline = asyncio.get_running_loop().time() + 5.0
        while not any(isinstance(msg, AgentFail) for msg in target.messages):
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.05)
        assert agent._task is not None
        await asyncio.wait_for(agent._task, timeout=2.0)
        try:
            fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
            readies = [msg for msg in target.messages if isinstance(msg, AgentReady)]
            assert len(fails) == 1
            assert fails[0].message == "Init rejected"
            assert fails[0].details == "bad token"
            assert not readies
        finally:
            await agent.stop()

    asyncio.run(run_rpc_error())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_leader_exit_fails_pending_prompt_when_child_holds_stdout_and_kills_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)

    pid_file = tmp_path / "survivor.pid"
    script = tmp_path / "leader_with_child.py"
    script.write_text(
        "import json, subprocess, sys\n"
        "p = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "sys.stdin.readline()\n"
        "sys.exit(0)\n",
        "utf-8",
    )

    async def run() -> None:
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
        await agent.start(target)  # type: ignore[arg-type]

        deadline = asyncio.get_running_loop().time() + 5.0
        while not (pid_file.exists() and pid_file.read_text().strip()):
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.05)

        child_pid = int(pid_file.read_text().strip())
        child = psutil.Process(child_pid)
        assert child.is_running()

        t0 = time.monotonic()
        stop_reason = await asyncio.wait_for(
            agent.acp_session_prompt([{"type": "text", "text": "hi"}]),
            timeout=3.0,
        )
        elapsed = time.monotonic() - t0
        assert stop_reason is None
        assert elapsed < 2.0
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=4.0)

        # The group is cleaned up while its id is known to be the agent's
        assert agent._pgid is None
        fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        assert [fail.message for fail in fails] == ["Agent exited"]

        end_wait = asyncio.get_running_loop().time() + 2.0
        while child.is_running():
            with suppress(psutil.NoSuchProcess):
                if child.status() == psutil.STATUS_ZOMBIE:
                    break
            assert asyncio.get_running_loop().time() < end_wait
            await asyncio.sleep(0.05)

    try:
        asyncio.run(run())
    finally:
        if pid_file.exists() and pid_file.read_text().strip():
            with suppress(ValueError, ProcessLookupError, OSError):
                os.kill(int(pid_file.read_text().strip()), signal.SIGKILL)


def test_stdout_eof_while_agent_alive_fails_pending_calls_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("toad.acp.agent.CLOSED_OUTPUT_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)

    script = tmp_path / "close_stdout.py"
    script.write_text(
        "import os, sys, time\n"
        "sys.stdin.readline()\n"
        "os.close(1)\n"
        "time.sleep(60)\n",
        "utf-8",
    )

    async def run() -> None:
        target = _DummyMessageTarget()
        # Without exec, the shell on Linux stays and holds the output open too
        agent = _make_agent(
            tmp_path, command="exec " + shlex.join([sys.executable, str(script)])
        )
        await agent.start(target)  # type: ignore[arg-type]
        deadline = asyncio.get_running_loop().time() + 5.0
        while agent._process is None:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.02)

        t0 = time.monotonic()
        stop_reason = await asyncio.wait_for(
            agent.acp_session_prompt([{"type": "text", "text": "hi"}]),
            timeout=10.0,
        )
        elapsed = time.monotonic() - t0
        assert stop_reason is None
        assert elapsed < 8.0
        # A new call fails at once
        with agent.request():
            call = api.session_new(str(tmp_path), [])
        with pytest.raises(jsonrpc.APIError):
            await asyncio.wait_for(call.wait(), timeout=1.0)
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=4.0)
        fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        assert len(fails) == 1
        await agent.stop()

    asyncio.run(run())


def test_nonzero_exit_mid_prompt_posts_single_agent_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)

    script = tmp_path / "nonzero_prompt.py"
    script.write_text(
        "import sys\n"
        "sys.stdin.readline()\n"
        "sys.stderr.write('prompt crashed')\n"
        "sys.stderr.flush()\n"
        "sys.exit(2)\n",
        "utf-8",
    )

    async def run() -> None:
        target = _DummyMessageTarget()
        agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
        await agent.start(target)  # type: ignore[arg-type]
        deadline = asyncio.get_running_loop().time() + 5.0
        while agent._process is None:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.02)

        stop_reason = await asyncio.wait_for(
            agent.acp_session_prompt([{"type": "text", "text": "hi"}]),
            timeout=5.0,
        )
        assert stop_reason is None
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=2.0)

        fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        assert len(fails) == 1
        assert "2" in fails[0].message
        assert "prompt crashed" in fails[0].details

        # A prompt sent to the dead agent fails where the user can see it
        assert await agent.acp_session_prompt([{"type": "text", "text": "hi"}]) is None
        fails = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        assert len(fails) == 2

    asyncio.run(run())


def test_oversized_rpc_response_and_agent_request_are_settled(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        class _RecordingStdin:
            def __init__(self) -> None:
                self.writes: list[bytes] = []

            def is_closing(self) -> bool:
                return False

            def write(self, data: bytes) -> None:
                self.writes.append(data)

        class _FakeProcess:
            returncode = None

            def __init__(self) -> None:
                self.stdin = _RecordingStdin()

        agent = _make_agent(tmp_path)
        fake_process = _FakeProcess()
        agent._process = fake_process  # type: ignore[assignment]

        with agent.request():
            call_head = api.session_new(str(tmp_path), [])
        with agent.request():
            call_tail = api.session_new(str(tmp_path), [])
        with agent.request():
            call_ok = api.session_new(str(tmp_path), [])

        assert call_head.id is not None
        assert call_tail.id is not None
        assert call_ok.id is not None
        fake_process.stdin.writes.clear()

        reader = asyncio.StreamReader(limit=MAX_LINE_BYTES)
        padding = b"x" * (MAX_LINE_BYTES + 100_000)
        chunk_size = 64 * 1024

        async def feed() -> None:
            lines = [
                # 1. Oversized RPC response with "id" at head
                b'{"jsonrpc":"2.0","id":'
                + str(call_head.id).encode("ascii")
                + b',"result":{"big":"'
                + padding
                + b'"}}\n',
                # 2. Oversized RPC response with "id" at tail
                b'{"jsonrpc":"2.0","result":{"big":"'
                + padding
                + b'"},"id":'
                + str(call_tail.id).encode("ascii")
                + b"}\n",
                # 3. Oversized agent request with "id" at tail
                b'{"jsonrpc":"2.0","method":"fs/write_text_file","params":{"content":"'
                + padding
                + b'"},"id":"agent-req-1"}\n',
                # 4. Subsequent normal RPC response for call_ok
                b'{"jsonrpc":"2.0","id":'
                + str(call_ok.id).encode("ascii")
                + b',"result":{"sessionId":"ok-after-oversized"}}\n',
            ]
            for payload in lines:
                for idx in range(0, len(payload), chunk_size):
                    reader.feed_data(payload[idx : idx + chunk_size])
                    await asyncio.sleep(0)
            reader.feed_eof()

        feeder = asyncio.create_task(feed())
        next_line = await agent._read_line(reader)
        eof_line = await agent._read_line(reader)
        await feeder

        with pytest.raises(jsonrpc.APIError) as exc_head:
            await asyncio.wait_for(call_head.wait(), timeout=5.0)
        assert "maximum line size" in exc_head.value.message

        with pytest.raises(jsonrpc.APIError) as exc_tail:
            await asyncio.wait_for(call_tail.wait(), timeout=5.0)
        assert "maximum line size" in exc_tail.value.message

        assert len(fake_process.stdin.writes) == 1
        err_reply = json.loads(fake_process.stdin.writes[0].decode("utf-8"))
        assert err_reply["id"] == "agent-req-1"
        assert err_reply["error"]["code"] == int(jsonrpc.ErrorCode.INVALID_REQUEST)

        # Agent remains alive and subsequent normal response succeeds
        parsed_ok = json.loads(next_line.decode("utf-8"))
        API.process_response(parsed_ok)
        assert await call_ok.wait() == {"sessionId": "ok-after-oversized"}
        assert eof_line == b""

    asyncio.run(run())


def _use_real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", _REAL_CREATE_SUBPROCESS_SHELL
    )
    monkeypatch.setattr(Agent, "start", _REAL_AGENT_START)
    monkeypatch.setattr(constants, "ACP_INITIALIZE", False)


async def _start_script(
    tmp_path: Path, source: str
) -> tuple[Agent, _DummyMessageTarget]:
    script = tmp_path / "agent_script.py"
    script.write_text(source, "utf-8")
    target = _DummyMessageTarget()
    agent = _make_agent(tmp_path, command=shlex.join([sys.executable, str(script)]))
    await agent.start(target)  # type: ignore[arg-type]
    deadline = asyncio.get_running_loop().time() + 5.0
    while agent._process is None:
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)
    return agent, target


def test_response_behind_a_backlog_survives_the_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Handling what the agent left takes longer than any idle period."""
    _use_real_processes(monkeypatch)

    async def run() -> None:
        agent, target = await _start_script(
            tmp_path,
            "import json, os, sys\n"
            "request = json.loads(sys.stdin.readline())\n"
            "for _ in range(400):\n"
            "    print(json.dumps({'jsonrpc': '2.0', 'method': 'none'}))\n"
            "print(json.dumps({'jsonrpc': '2.0', 'id': request['id'],"
            " 'result': {'stopReason': 'end_turn'}}))\n"
            "sys.stdout.flush()\n"
            "os._exit(0)\n",
        )
        log = agent.log

        def slow_log(line: str) -> None:
            time.sleep(0.002)
            log(line)

        agent.log = slow_log  # type: ignore[method-assign]
        stop_reason = await asyncio.wait_for(
            agent.acp_session_prompt([{"type": "text", "text": "hi"}]), timeout=10.0
        )
        assert stop_reason == "end_turn"
        await agent.stop()

    asyncio.run(run())


def test_closed_output_then_slow_failure_reports_the_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_real_processes(monkeypatch)

    async def run() -> None:
        agent, target = await _start_script(
            tmp_path,
            "import os, sys, time\n"
            "sys.stderr.write('slow failure')\n"
            "sys.stderr.flush()\n"
            "os.close(1)\n"
            "time.sleep(1)\n"
            "os._exit(3)\n",
        )
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=5.0)
        (fail,) = [msg for msg in target.messages if isinstance(msg, AgentFail)]
        assert "3" in fail.message and "slow failure" in fail.details

    asyncio.run(run())


@pytest.mark.parametrize(
    "line",
    [
        # The id is in neither sample
        b'{"jsonrpc":"2.0","result":"%(pad)s",' + b'"id":%(id)d,"_meta":"%(pad)s"}\n',
        # A batch
        b'[{"jsonrpc":"2.0","id":%(id)d,"result":"%(pad)s"}]\n',
        # Values the decoder refuses
        b'{"jsonrpc":"2.0","result":' + b"1" * 10_000 + b',"x":"%(pad)s"}\n',
        b'{"jsonrpc":"2.0","result":' + b"[" * 60_000 + b'"%(pad)s"}\n',
    ],
    ids=["middle", "batch", "digits", "nested"],
)
def test_oversized_response_that_cannot_be_matched_fails_the_calls(
    tmp_path: Path, line: bytes
) -> None:
    async def run() -> None:
        class _FakeStdin:
            def is_closing(self) -> bool:
                return False

            def write(self, data: bytes) -> None:
                pass

        class _FakeProcess:
            returncode = None
            stdin = _FakeStdin()

        agent = _make_agent(tmp_path)
        agent._process = _FakeProcess()  # type: ignore[assignment]
        with agent.request():
            call = api.session_new(str(tmp_path), [])
        reader = asyncio.StreamReader(limit=100_000)
        reader.feed_data(line % {b"id": call.id, b"pad": b"x" * 200_000})
        reader.feed_data(b"next\n")
        reader.feed_eof()
        assert await asyncio.wait_for(agent._read_line(reader), 5.0) == b"next\n"
        with pytest.raises(jsonrpc.APIError):
            await asyncio.wait_for(call.wait(), timeout=1.0)

    asyncio.run(run())


def test_oversized_notification_leaves_calls_waiting(tmp_path: Path) -> None:
    agent = _make_agent(tmp_path)
    failed: list[object] = []
    agent._fail_call = lambda *args, **kwargs: failed.append(args)  # type: ignore
    agent._pending_calls = {1: object()}  # type: ignore[dict-item]
    head = b'{"jsonrpc":"2.0","method":"session/update","params":{"text":"xxx'
    agent._handle_oversized_line(head, b'xxx"}}')
    assert failed == []


def test_stop_ends_the_agent_if_the_session_cannot_be_updated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_real_processes(monkeypatch)

    async def fail(self: object, pk: int) -> None:
        raise OSError("disk")

    monkeypatch.setattr("toad.acp.agent.DB.session_update_last_used", fail)

    async def run() -> None:
        agent, target = await _start_script(tmp_path, "import time\ntime.sleep(60)\n")
        process = agent._process
        assert process is not None
        agent.session_pk = 1
        await asyncio.wait_for(agent.stop(), timeout=6.0)
        assert process.returncode is not None

    asyncio.run(run())


def test_cancelled_stop_kills_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_real_processes(monkeypatch)

    async def wait(self: object, pk: int) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr("toad.acp.agent.DB.session_update_last_used", wait)

    async def run() -> None:
        agent, target = await _start_script(tmp_path, "import time\ntime.sleep(60)\n")
        process = agent._process
        assert process is not None
        agent.session_pk = 1
        stop = asyncio.create_task(agent.stop())
        await asyncio.sleep(0.2)
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)
        assert await asyncio.wait_for(process.wait(), timeout=3.0) != 0
        assert agent._agent_task is not None
        await asyncio.wait_for(agent._agent_task, timeout=4.0)

    asyncio.run(run())
