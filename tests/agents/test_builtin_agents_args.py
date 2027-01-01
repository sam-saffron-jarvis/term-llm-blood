#!/usr/bin/env python3
"""Built-in ask agent argument forms over the loopback provider.

Run with:
    python3 -B tests/agents/test_builtin_agents_args.py /absolute/path/to/term-llm

The real developer preference shape is synthesized in the fixture config.
Explicit -p/--provider must win before or after @developer, --agent developer,
or -a developer. The positional shortcut is stripped from the user prompt;
explicit agent flags preserve a later standalone @mention in that prompt.
"""

from ask_driver import Ask
from developer_context_fixture import authored_user, offers_plan

MODEL_SPEC = "ollama:qwen3.5:9b"
MODEL = "qwen3.5:9b"
CONFIG = """agents:
  use_builtin: true
  preferences:
    developer:
      provider: agy-bin
      model: gemini-4-neon-high
      spawn_max_depth: 2
      allowed_models: ["ollama:*", "chatgpt:*", "agy-bin:gemini-4-neon-high"]
"""

CASES = (
    (
        "@developer with provider before",
        ("-p", MODEL_SPEC, "@developer", "Explain", "Java"),
        "Explain Java",
    ),
    (
        "@developer with provider after",
        ("@developer", "Explain", "Java", "-p", MODEL_SPEC),
        "Explain Java",
    ),
    (
        "@developer preserves a later mention in one prompt argument",
        ("-p", MODEL_SPEC, "@developer", "Explain Java @Deprecated"),
        "Explain Java @Deprecated",
    ),
    (
        "--agent with --provider before",
        ("--provider", MODEL_SPEC, "--agent", "developer", "Explain", "Java", "@Deprecated"),
        "Explain Java @Deprecated",
    ),
    (
        "--agent with --provider after",
        ("--agent", "developer", "Explain", "Java", "@Deprecated", "--provider", MODEL_SPEC),
        "Explain Java @Deprecated",
    ),
    (
        "-a with provider before",
        ("-p", MODEL_SPEC, "-a", "developer", "Explain", "Java", "@Deprecated"),
        "Explain Java @Deprecated",
    ),
    (
        "-a with provider after",
        ("-a", "developer", "Explain", "Java", "@Deprecated", "-p", MODEL_SPEC),
        "Explain Java @Deprecated",
    ),
)


def check_request(label, request, expected_user):
    messages = request.get("messages")
    assert isinstance(messages, list), (label, request)
    users = [message.get("content") for message in messages if message.get("role") == "user"]
    user, = users
    assert authored_user(user, plan=offers_plan(request)) == expected_user, (label, users, request)
    systems = [message.get("content") for message in messages if message.get("role") == "system"]
    assert systems and all(isinstance(system, str) for system in systems), (label, messages, request)
    system = "\n".join(systems)
    assert "You are a developer agent" in system, (label, system[:500])
    assert "{{git_repo}}" not in system, (label, system[:500])
    assert request.get("model") == MODEL, (label, request.get("model"))
    names = {entry["function"]["name"] for entry in request.get("tools") or []}
    assert {"read_file", "shell", "spawn_agent"} <= names and "queue_agent" not in names, (label, names)


def check():
    for label, args, expected_user in CASES:
        with Ask(args=args, question=None, turns=[["ok"]], config_suffix=CONFIG) as f:
            assert f.finish(timeout=8) == 0, (label, f.stdout, f.stderr)
            assert len(f.requests) == 1, (label, f.requests)
            check_request(label, f.requests[0], expected_user)


if __name__ == "__main__":
    check()
    print(
        "ok: ask @developer, --agent, and -a accept providers on either side without "
        "leaking the selector; explicit agents preserve later @mentions"
    )
