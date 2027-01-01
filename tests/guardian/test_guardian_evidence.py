#!/usr/bin/env python3
"""Verify Guardian receives exact shell evidence and denial prevents execution."""

import json

from guardian_fixture import DENY, SHELL, Guard


def section(text, name):
    _, start, rest = text.partition(f">>> {name} START\n")
    body, end, _ = rest.partition(f"\n>>> {name} END\n")
    assert start and end, (name, text)
    return body


def test_shell_evidence():
    prompt = 'Please append "x" to the local count.txt file.'
    with Guard(calls=[SHELL, SHELL], verdicts=[DENY, DENY], tools="shell") as g:
        result = g.run(prompt=prompt)
        assert result.returncode == 0 and "FINISHED" in result.stdout, result
        assert g.reviews, "the shell request never reached Guardian"
        evidence = next(
            m["content"] for m in g.reviews[0]["messages"]
            if m["role"] == "user" and isinstance(m.get("content"), str)
            and ">>> APPROVAL REQUEST START" in m["content"]
        )
        transcript = section(evidence, "TRANSCRIPT")
        entries = [json.loads(line) for line in transcript.splitlines()
                   if line.startswith("{")]
        assert any(e["role"] == "user" and e["text"] == prompt for e in entries), entries
        request = section(evidence, "APPROVAL REQUEST")
        action = json.loads(request[request.index("{"):])
        assert action["type"] == "shell", action
        assert action["command"] == SHELL[1]["command"], action
        assert action["workdir"] == str(g.root.resolve()), action
        assert not (g.root / "count.txt").exists(), "a denied shell request ran"


if __name__ == "__main__":
    test_shell_evidence()
