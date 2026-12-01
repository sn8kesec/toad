"""A scriptable ACP agent.

    python fake_agent.py SCRIPT.json

The script is an object with a `prompt` key: a list of steps to run for each prompt.
A step is an object with one key:

- `text`: send an agent message chunk
- `update`: send a session update
- `response`: respond to the prompt with a result
- `permission`: request permission (parameters of the request), and wait for the answer
- `fill`: send a message chunk with this many characters
- `sleep`: wait for a number of seconds
- `stderr`: write to stderr
- `touch`: create a file
- `exit`: exit with a return code
- `log`: replay the agent messages of a Toad log, as `{"path": ..., "delay": ...}`
"""

import json
import sys
import time

SESSION_ID = "fake-session"


def send(**message) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()


def send_update(update: dict) -> None:
    send(method="session/update", params={"sessionId": SESSION_ID, "update": update})


def send_text(text: str) -> None:
    send_update(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
        }
    )


def replay_log(path: str, delay: float) -> None:
    with open(path, encoding="utf-8") as log_file:
        for line in log_file:
            sender, _, body = line.partition(" ")
            if not sender.startswith("["):
                # A timestamp, which older logs do not have
                sender, _, body = body.partition(" ")
            if sender != "[agent]":
                continue
            try:
                message = json.loads(body)
            except ValueError:
                continue
            if message.get("method") == "session/update":
                send_update(message["params"]["update"])
                time.sleep(delay)


def run_steps(steps: list[dict], request_id: int) -> None:
    for step_no, step in enumerate(steps):
        ((kind, value),) = step.items()
        match kind:
            case "text":
                send_text(value)
            case "fill":
                send_text("x" * value)
            case "update":
                send_update(value)
            case "response":
                send(id=request_id, result=value)
            case "permission":
                params = {"sessionId": SESSION_ID, **value}
                send(id=f"p{step_no}", method="session/request_permission", params=params)
                sys.stdin.readline()
            case "sleep":
                time.sleep(value)
            case "stderr":
                sys.stderr.write(value)
            case "touch":
                open(value, "w").close()
            case "exit":
                sys.exit(value)
            case "log":
                replay_log(value["path"], value["delay"])
            case _:
                raise ValueError(f"unknown step {kind!r}")


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as script_file:
        script = json.load(script_file)
    for line in sys.stdin:
        request = json.loads(line)
        request_id = request.get("id")
        match request.get("method"):
            case "initialize":
                send(
                    id=request_id,
                    result={"protocolVersion": 1, "agentCapabilities": {}},
                )
            case "session/new":
                send(id=request_id, result={"sessionId": SESSION_ID})
            case "session/prompt":
                run_steps(script["prompt"], request_id)


if __name__ == "__main__":
    main()
