#!/usr/bin/env python3
"""Inline includes resolve relative to their owning bundle and nested file."""

from ask_driver import Ask

BUNDLE = ".config/term-llm/agents/fixture"
ARGS = ("@fixture", "--tools=none")


def files(system, extra):
    return {f"{BUNDLE}/{name}": body for name, body in {
        "agent.yaml": "name: fixture\nagents_md: false\n", "system.md": system, **extra,
    }.items()}


def check():
    tree = files("Before {{ file : parts/one.md }} after {{file:missing.md}} {{file:../../outside.md}}", {
        "parts/one.md": "one/{{file:two.md}}",
        "parts/two.md": "{{provider_model}} {{!git_branch}} {{unknown}}",
    })
    tree[f"{BUNDLE}/../../outside.md"] = "DO NOT DISCLOSE"
    tree[f"{BUNDLE}/agent.yaml"] += "include: [appendix.md]\n"
    tree[f"{BUNDLE}/appendix.md"] = "Appendix: {{model}}."
    with Ask(args=ARGS, files=tree) as ask:
        assert ask.finish(4) == 0, ask.stderr
        system = ask.requests[0]["messages"][0]["content"]
        assert system == ("Before one/ollama:fixture {{git_branch}} {{unknown}} after "
                          "{{file:missing.md}} {{file:../../outside.md}}\n\n---\n\nAppendix: fixture."), system

    with Ask(args=ARGS, files=files("{{ env : TEST_SECRET }}", {}),
             env={"TEST_SECRET": "DO NOT DISCLOSE"}) as ask:
        assert ask.finish(4) != 0 and not ask.requests, (ask.stdout, ask.stderr)
        assert b"DO NOT DISCLOSE" not in ask.stderr

    for extra, error in [({"1.md": "{{file:./1.md}}"}, b"include cycle"),
                         ({f"{n}.md": "{{file:" + str(n + 1) + ".md}}"
                           for n in range(1, 12)}, b"include depth")]:
        with Ask(args=ARGS, files=files("{{file:1.md}}", extra)) as ask:
            assert ask.finish(4) != 0 and not ask.requests, (ask.stdout, ask.stderr)
            assert error in ask.stderr, ask.stderr


if __name__ == "__main__":
    check()
