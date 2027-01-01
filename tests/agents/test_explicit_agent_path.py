#!/usr/bin/env python3
"""Project agents require explicit selection and never shadow a named user agent."""

from ask_driver import Ask

PROJECT = "term-llm-agents/developer"
USER = ".config/term-llm/agents/developer"
FILES = {
    f"{PROJECT}/agent.yaml": "name: developer\nagents_md: false\n",
    f"{PROJECT}/system.md": "Project override.",
    f"{USER}/agent.yaml": "name: developer\nagents_md: false\n",
    f"{USER}/system.md": "User override.",
}


def check():
    for selector, want in ((f"./{PROJECT}", "Project override."),
                           (PROJECT, "Project override."),
                           ("developer", "User override.")):
        with Ask(args=("--agent", selector, "--tools=none"), files=FILES) as ask:
            assert ask.finish(4) == 0, (selector, ask.stderr)
            assert ask.requests[0]["messages"][0] == {"role": "system", "content": want}
    with Ask(args=("--agent", f"{PROJECT}/../developer", "--tools=none"), files=FILES) as ask:
        assert ask.finish(4) != 0 and not ask.requests, (ask.stdout, ask.stderr)
        assert b"unsafe explicit agent directory" in ask.stderr


if __name__ == "__main__":
    check()
