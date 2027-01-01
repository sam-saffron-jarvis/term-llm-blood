"""Ask streaming CLI flag scanning, using only a loopback provider fixture."""

import json

from ask_driver import Ask


def request(session):
    code = session.finish()
    assert code == 0, (code, session.stdout, session.stderr)
    assert session.stderr == b"", session.stderr
    assert len(session.requests) == 1, session.requests
    return session.requests[0]


def assert_messages(body, user, system="You are a helpful assistant."):
    expected = [] if system is None else [{"role": "system", "content": system}]
    expected.append({"role": "user", "content": user})
    assert body["messages"] == expected, body["messages"]


def test_boolean_values():
    # Explicit false must undo a previous true (including a shorthand alias).
    args = ["--json=1", "-t", "--text=false", "--porcelain", "--porcelain=FALSE", "--json=0"]
    with Ask(args=args, tty=True, turns=[["**bold**"]]) as session:
        assert_messages(request(session), "Summarize latency.")
        assert "bold" in session.text, session.stdout
        assert "**bold**" not in session.text, session.stdout
        assert "session.started" not in session.text, session.stdout

    # A bare bool flag is true; a separate token is still an operand.
    with Ask(args=["--json", "false"], question="is a literal") as session:
        assert_messages(request(session), "false is a literal")
        events = [json.loads(line) for line in session.stdout.splitlines()]
        assert events[0]["type"] == "session.started", events
        assert events[-1]["type"] == "done", events

    with Ask(args=["--text=not-a-bool"]) as session:
        assert session.finish() != 0, session.stdout
        assert not session.requests, session.requests
        assert b"--text" in session.stderr, session.stderr


def test_marker_and_flag_values():
    # The first -- is a system-message value; only the second is a marker.
    # After the marker even valid options, an unknown flag, and -- itself
    # must be preserved as authored question text.
    args = ["Begin", "-m", "--", "-p", "ollama:fixture:literal", "--",
            "--json", "--trace", "--tools=read_file", "--file=missing.txt",
            "--unknown", "--"]
    with Ask(args=args, question=None) as session:
        body = request(session)
        assert body["model"] == "fixture:literal", body
        assert not body.get("tools"), body
        assert_messages(body, "Begin --json --trace --tools=read_file "
                        "--file=missing.txt --unknown --", system="--")
        assert session.stdout == b"Hello world\n\n", session.stdout

    # A flags-looking value before the marker is not a second option either.
    with Ask(args=["--system-message", "--json", "--no-search",
                   "--no-web-fetch=true"]) as session:
        body = request(session)
        assert_messages(body, "Summarize latency.", system="--json")
        assert not body.get("tools"), body
        assert session.stdout == b"Hello world\n\n", session.stdout


def test_attached_values():
    args = ["Start", "-pollama:fixture:attached", "-mUse exact wording.",
            "--max-output-tokens=0x20", "--timeout=0", "-fnotes.txt",
            "--file=--trace", "end"]
    with Ask(args=args, question=None,
             files={"notes.txt": "FIRST_ATTACHMENT\n", "--trace": "SECOND_ATTACHMENT\n"}) as session:
        body = request(session)
        assert body["model"] == "fixture:attached", body
        assert body.get("max_tokens") == 32, body
        prompt = body["messages"][-1]["content"]
        assert_messages(body, prompt, system="Use exact wording.")
        assert prompt.count("FIRST_ATTACHMENT") == 1, prompt
        assert prompt.count("SECOND_ATTACHMENT") == 1, prompt
        assert prompt.index("FIRST_ATTACHMENT") < prompt.index("SECOND_ATTACHMENT"), prompt
        assert prompt.endswith("\n\nStart end"), prompt


def test_config_instructions():
    instructions = 'Keep "quotes" # and café.\nKeep the second line.'
    encoded = json.dumps(instructions, ensure_ascii=False)
    config_suffix = (
        f"ask:\n  instructions: {encoded}\n"
        "exec:\n  instructions: wrong task\n"
    )
    cases = [([], instructions),
             (["--system-message=CLI override"], "CLI override"),
             (["--system-message="], None)]
    for args, system in cases:
        with Ask(args=args, config_suffix=config_suffix) as session:
            assert_messages(request(session), "Summarize latency.", system=system)

    # An explicit empty setting stays empty instead of taking the default.
    with Ask(config_suffix='ask:\n  instructions: ""\n') as session:
        assert_messages(request(session), "Summarize latency.", system=None)


if __name__ == "__main__":
    test_boolean_values()
    test_marker_and_flag_values()
    test_attached_values()
    test_config_instructions()
    print("stream flags: ok")
