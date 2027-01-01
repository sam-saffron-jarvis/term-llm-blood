#!/usr/bin/env python3
"""Race two config set subprocesses: python3 -B tests/config/test_scalar_serial.py /path/to/term-llm."""

import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time


# Both children reach the same gate before the parent releases either. Exec
# replaces each launcher with the real CLI; there is no product-side test hook.
GATED_EXEC = """
import os, sys
ready, gate = map(int, sys.argv[1:3])
os.write(ready, b'r')
os.close(ready)
assert os.read(gate, 1) == b''
os.close(gate)
os.execv(sys.argv[3], sys.argv[3:])
"""
TIMEOUT = 5
EDITS = (("ask.max_turns", "71"), ("exec.suggestions", "13"))
# A larger, still ordinary YAML file widens the opportunity for both CLI
# processes to read the same snapshot if the writer is not serialized.
PADDING = (b"# " + b"x" * 998 + b"\n") * 256


def document(selected):
    ask = 71 if 0 in selected else 2
    suggestions = 13 if 1 in selected else 4
    return (
        b"# preserve this heading\n"
        + f"ask:\n  max_turns: {ask} # ask\n".encode()
        + PADDING
        + f"exec: {{suggestions: {suggestions}}} # exec\n".encode()
        + b"unrelated:\n  - {flag: true, text: 'leave me alone'}\n"
    )


def race(commands, root, env):
    ready_read, ready_write = os.pipe()
    gate_read, gate_write = os.pipe()
    children = []
    try:
        try:
            for command in commands:
                children.append(subprocess.Popen(
                    [sys.executable, "-B", "-c", GATED_EXEC,
                     str(ready_write), str(gate_read), *command],
                    pass_fds=(ready_write, gate_read), cwd=root, env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                ))
            ready = b""
            deadline = time.monotonic() + TIMEOUT
            while len(ready) < len(children):
                readable, _, _ = select.select([ready_read], [], [], max(0, deadline - time.monotonic()))
                assert readable, "concurrent config setters did not reach the start gate"
                chunk = os.read(ready_read, len(children) - len(ready))
                assert chunk, "config setters closed the readiness pipe before signaling"
                ready += chunk
            assert ready == b"r" * len(children)
        finally:
            os.close(gate_write)  # EOF releases both children together.
            os.close(gate_read)
            os.close(ready_read)
            os.close(ready_write)

        results = []
        for command, child in zip(commands, children):
            stdout, stderr = child.communicate(timeout=TIMEOUT)
            results.append(subprocess.CompletedProcess(command, child.returncode, stdout, stderr))
        return results
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=TIMEOUT)


def check_success(result, expected):
    assert result.returncode == 0, result
    assert result.stdout == expected and result.stderr == b"", result


def check_serial(binary, root):
    env = {"PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1", "TERM_LLM_OFFLINE": "1"}
    for name in ("HOME", "XDG_CONFIG_HOME", "TMPDIR"):
        directory = root / name.lower()
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    parent = root / "config"
    parent.mkdir(mode=0o700)
    config = parent / "config.yaml"
    cli = [str(binary), "--config", str(config), "config"]
    commands = [[*cli, "set", key, value] for key, value in EDITS]

    def run(command):
        return subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=TIMEOUT)

    for attempt in range(6):
        config.write_bytes(document(set()))
        config.chmod(0o600)
        results = race(commands, root, env)
        succeeded = set()
        for index, ((key, value), result) in enumerate(zip(EDITS, results)):
            if result.returncode == 0:
                check_success(result, f"{key} = {value}\n".encode())
                succeeded.add(index)
            else:
                assert result.returncode > 0 and result.stdout == b"" and result.stderr, result
        assert succeeded, f"both concurrent config setters failed: {results!r}"
        assert config.read_bytes() == document(succeeded), (
            f"round {attempt + 1}: config does not contain exactly the successful edits"
        )
        assert set(parent.iterdir()) == {config}, f"round {attempt + 1}: race left config directory artifacts"

        # A stale/conflicting edit may fail cleanly, but its retry must apply
        # without undoing the write that won the race.
        for index, (key, value) in enumerate(EDITS):
            if index not in succeeded:
                check_success(run(commands[index]), f"{key} = {value}\n".encode())
        assert config.read_bytes() == document({0, 1}), f"round {attempt + 1}: incomplete or damaged config"
        assert set(parent.iterdir()) == {config}, f"round {attempt + 1}: unexpected config directory artifacts"

    for key, value in EDITS:
        check_success(run([*cli, "get", key]), f"{value}\n".encode())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} TERM_LLM_BINARY")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="term-llm-a51-serial-") as scratch:
        check_serial(binary, Path(scratch))
    print("A51 serial config edits: ok")
