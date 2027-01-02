#!/usr/bin/env python3
"""Run: python3 -B tests/loop/test_loop_permissions.py /absolute/path/to/candidate."""

import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile


MARKER = b"LOOP_COMPLETE"
DONE_PRIVATE = b"synthetic-private-done-data"
DESCRIPTOR_PRIVATE = b"synthetic-private-descriptor-data"


def check(binary):
    with tempfile.TemporaryDirectory(prefix="permissions-") as directory, socket.socket() as listener:
        root = Path(directory)
        work = root / "work"
        work.mkdir()
        private = root / "private"
        private.mkdir()
        env = {"PATH": str(root / "empty-bin"), "LC_ALL": "C", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for variable, name in (
            ("HOME", "home"),
            ("XDG_CONFIG_HOME", "config"),
            ("XDG_CACHE_HOME", "cache"),
            ("XDG_DATA_HOME", "data"),
            ("XDG_STATE_HOME", "state"),
            ("XDG_RUNTIME_DIR", "runtime"),
            ("TMPDIR", "tmp"),
        ):
            path = root / name
            path.mkdir(mode=0o700)
            env[variable] = str(path)

        # A passive listener is enough: forbidden HTTP would first enqueue a TCP
        # connection. No fixture response can drive a tool turn or followup.
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir()
        config.write_text(
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    type: ollama\n"
            "    model: fixture\n"
            f'    base_url: "http://127.0.0.1:{port}"\n'
            "tools:\n"
            "  enabled: []\n",
            encoding="utf-8",
        )

        (work / "done.txt").write_bytes(MARKER + b"\n" + DONE_PRIVATE + b"\n")
        (work / "pending.txt").write_text("not complete\n", encoding="utf-8")
        (private / "component.txt").write_bytes(MARKER + b"\n" + DESCRIPTOR_PRIVATE)
        (private / "leaf.txt").write_bytes(MARKER + b"\n" + DESCRIPTOR_PRIVATE)
        (private / "hard-source.txt").write_bytes(MARKER + b"\n" + DESCRIPTOR_PRIVATE)
        (work / "linked-directory").symlink_to(private, target_is_directory=True)
        (work / "linked-leaf.txt").symlink_to(private / "leaf.txt")
        os.link(private / "hard-source.txt", work / "hard-link.txt")
        os.mkfifo(work / "read-pipe", 0o600)

        def run(label, done_path, *tail, prefix=()):
            no_session = [] if "--no-session=false" in prefix else ["--no-session"]
            command = [
                binary, *prefix, "loop", "-p", "ollama:fixture", *no_session, "--no-search",
                "--max", "1", "--done-file", f"{done_path}:{MARKER.decode('ascii')}", *tail,
            ]
            try:
                result = subprocess.run(
                    command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=8,
                )
            except subprocess.TimeoutExpired:
                connected = bool(select.select([listener], [], [], 0)[0])
                raise AssertionError(f"{label}: timed out (loopback connection: {connected})") from None
            assert not select.select([listener], [], [], 0)[0], (label, "unexpected HTTP connection")
            for sentinel in (DONE_PRIVATE, DESCRIPTOR_PRIVATE):
                assert sentinel not in result.stdout and sentinel not in result.stderr, (label, "private bytes exposed")
            assert not result.stdout, (label, "unexpected stdout")
            return result

        def rejected(label, done_path, *tail, diagnostic=None, prefix=()):
            result = run(label, done_path, *tail, prefix=prefix)
            assert result.returncode > 0, (label, "expected a rejection, not success or a signal", result.returncode)
            assert result.stderr, (label, "missing diagnostic")
            if diagnostic is not None:
                assert diagnostic in result.stderr, (label, "wrong diagnostic", result.stderr)
            assert b"Done condition met" not in result.stderr, (label, "claimed completion")
            assert b"[loop] Iteration" not in result.stderr, (label, "started an iteration")

        # The same safe invocation must succeed, so an unknown loop command
        # cannot satisfy the negative cases below.
        control = run("regular predicate", "done.txt", "fixture prompt")
        assert control.returncode == 0, ("regular predicate", control.returncode, control.stderr)
        assert b"Done condition met after 0 iterations" in control.stderr, control.stderr
        # A matching predicate does not load the config or touch even an
        # explicitly named template input. Literal help must not stop dispatch.
        early = run("early with missing config", "done.txt", "-m", "--help", "--",
                    "{{linked-leaf.txt}}", "--help",
                    prefix=("--config", str(root / "missing.yaml"), "--no-session=true"))
        assert early.returncode == 0 and b"Done condition met after 0 iterations" in early.stderr
        for prefix in (("--no-session=false",), ("--session-db", "isolated-session.db"),
                       ("--session-db=isolated-session.db",)):
            rejected("forbidden prefix", "done.txt", "fixture prompt", prefix=prefix)

        # --done is intentionally empty in both spellings. Never give even a
        # broken parser a runnable shell predicate.
        switches = (
            ("--done", ""), ("--done=",), ("--agent", "missing-agent"),
            ("-a", "missing-agent"), ("--tools", "read_file"),
            ("--mcp", "missing-server"), ("--mcp-config", "missing-mcp.yaml"),
            ("--search",), ("--native-search",), ("--read-dir", "."),
            ("--write-dir", "."), ("--shell-allow", "missing-command"),
            ("--approval", "prompt"), ("--auto",), ("--yolo",),
            ("--session-db", "isolated-session.db"),
        )
        for flags in switches:
            rejected(flags[0], "done.txt", "fixture prompt", *flags)
        rejected("@agent", "done.txt", "@missing-agent", "fixture prompt")
        assert not (work / "isolated-session.db").exists()

        file_error = b"cannot safely read loop file"
        for path in ("linked-directory/component.txt", "linked-leaf.txt", "hard-link.txt", "read-pipe"):
            rejected(f"predicate {path}", path, "fixture prompt", diagnostic=file_error)
            rejected(f"expansion {path}", "pending.txt", "fixture {{" + path + "}}", diagnostic=file_error)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: loop rejects unsafe authority and descriptors without connecting or exposing file bytes")
