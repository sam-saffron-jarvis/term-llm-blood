"""Exercise exact and inferred shell permissions with a disposable agent."""

import json

from ask_driver import Ask, tool


PROFILE = ".config/term-llm/agents/shell-policy"
MANIFEST = """name: shell-policy
tools:
  enabled: [shell]
shell:
  allow: ['printf *']
  scripts:
    fixture: 'printf "${FIXTURE-boundary}" > exact.txt'
    denied_directory: 'printf wrong > wrong-dir.txt'
"""
EXACT = 'printf "${FIXTURE-boundary}" > exact.txt'


def shell_call(call_id, command, **options):
    return tool(id=call_id, name="shell", arguments=json.dumps({"command": command, **options}))


def shell_permissions():
    turns = [
        [shell_call("exact", f" \t{EXACT}\n")],
        [shell_call("compound", "printf first && printf second | printf third")],
        [shell_call("redirect", "printf wrong > redirect.txt")],
        [shell_call("env", EXACT, env={"FIXTURE": "wrong"})],
        [shell_call("comment", "printf listed # '\nprintf wrong > comment.txt\n# '")],
        [shell_call("cwd", f"cd 'two words' && {EXACT}")],
        [shell_call("unsafe-cwd", "cd 'two words/..' && printf wrong > wrong-dir.txt")],
        [shell_call("implicit", "pwd")],
        ["Shell policy complete"],
    ]
    with Ask(args=("--approval", "prompt", "@shell-policy"), turns=turns, start=0, gap=0,
             files={f"{PROFILE}/agent.yaml": MANIFEST, f"{PROFILE}/system.md": "Shell fixture.",
                    "two words/input": "fixture"}) as run:
        assert run.finish(timeout=12) == 0, (run.stdout, run.stderr)
        assert len(run.requests) == len(turns), run.requests
        results = {msg["tool_call_id"]: msg["content"]
                   for msg in run.requests[-1]["messages"] if msg["role"] == "tool"}
        assert results.keys() == {"exact", "compound", "redirect", "env", "comment", "cwd", "unsafe-cwd", "implicit"}, results
        assert not (run.root / "redirect.txt").exists()
        assert not (run.root / "comment.txt").exists()
        assert not (run.root / "wrong-dir.txt").exists()
        assert (run.root / "exact.txt").read_text() == "boundary", results
        assert (run.root / "two words" / "exact.txt").read_text() == "boundary", results
        assert "firstthird" in results["compound"], results
        for call_id in ("redirect", "env", "comment", "implicit"):
            lowered = results[call_id].lower()
            assert any(hint in lowered for hint in ("denied", "not allowed", "approval")), results
        assert "workspace" in results["unsafe-cwd"].lower(), results


def glob_permissions():
    allowed = {"shallow": "src/main.go", "deep": "src/lib/main.go", "zero": "tree"}
    turns = [[shell_call(call_id, f"printf {path}")] for call_id, path in allowed.items()]
    turns += [
        [shell_call("null-env", "printf env-marker", env=None)],
        [shell_call("unmatched", "printf src/lib/main.txt")],
        [shell_call("triple", "printf xyz/lib/deep/item")],
        ["Glob policy complete"],
    ]
    manifest = MANIFEST.replace(
        "['printf *']", "['printf src/**/*.go', 'printf tree/**', 'printf xyz/***/item', 'printf env-marker']"
    )
    with Ask(args=("--approval", "prompt", "@shell-policy"), turns=turns, start=0, gap=0,
             files={f"{PROFILE}/agent.yaml": manifest, f"{PROFILE}/system.md": "Glob fixture."}) as run:
        assert run.finish(timeout=12) == 0, (run.stdout, run.stderr)
        assert len(run.requests) == len(turns), run.requests
        results = {msg["tool_call_id"]: msg["content"]
                   for msg in run.requests[-1]["messages"] if msg["role"] == "tool"}
        for call_id, path in allowed.items():
            assert f"stdout:\n{path}\n" in results[call_id], results
        assert "stdout:\nenv-marker\n" in results["null-env"], results
        for denied in ("unmatched", "triple"):
            assert "approval" in results[denied].lower(), results
            assert "stdout:" not in results[denied], results


if __name__ == "__main__":
    shell_permissions()
    glob_permissions()
