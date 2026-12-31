#!/usr/bin/env python3
"""Interrupt a native swarm with two live and two queued members (Linux)."""

import json
import os
from pathlib import Path
import signal
import sys
from threading import Event, Lock

from n06_swarm_fixture import MODEL, SELECTOR, SwarmFixture


PROMPTS = ("cancel-active-alpha", "cancel-active-beta", "cancel-queued-gamma", "cancel-queued-delta")


def process_identity(pid):
    """Read (parent PID, start ticks), including for unreaped zombies."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except FileNotFoundError:
        return None
    # comm can contain spaces or parentheses; the tail starts at field 3.
    fields = stat.rsplit(b")", 1)[1].split()
    return int(fields[1]), int(fields[19])


def track_children(parent, tracked):
    """Pin only direct children of the exact CLI we launched, not other PIDs."""
    for path in Path(f"/proc/{parent}/task").glob("*/children"):
        try:
            pids = path.read_text().split()
        except FileNotFoundError:
            continue
        for pid_text in pids:
            pid = int(pid_text)
            identity = process_identity(pid)
            if identity is None or identity[0] != parent:
                continue
            key = (pid, identity[1])
            if key in tracked:
                continue
            try:
                fd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            if process_identity(pid) == identity:
                tracked[key] = fd
            else:
                os.close(fd)


def assert_receipts(stdout):
    assert stdout.endswith(b"\n"), stdout
    rows = [json.loads(line) for line in stdout[:-1].split(b"\n")]
    assert len(rows) == 4, rows
    by_id = {row["id"]: row for row in rows}
    assert set(by_id) == {"w01", "w02", "w03", "w04"}, rows
    for member, row in by_id.items():
        assert (row["agent"], row["provider"], row["model"]) == ("developer", "chatgpt", MODEL), row
        assert "output" not in row, row
        expected = "interrupted" if member in {"w01", "w02"} else "not started: interrupted"
        assert row["error"] == expected, row


def main(binary):
    stalled = Event()
    release = Event()
    lock = Lock()
    requests = []

    def reply(body, _index):
        with lock:
            requests.append(json.dumps(body))
            if len(requests) == 2:
                stalled.set()
        if not release.wait(30):
            return (500, "test barrier expired")
        return "late answer must never be emitted"

    with SwarmFixture(binary, reply) as fixture:
        roster = Path(fixture.cwd) / "cancel-roster.js"
        roster.write_text("export default " + json.dumps({
            "agents": [{"agent": "developer", "prompt": prompt} for prompt in PROMPTS],
            "tools": [],
        }) + ";\n", encoding="utf-8")
        proc = fixture.popen(
            "--config", str(fixture.config), "swarm", "--json", "--provider", SELECTOR,
            "--concurrency=2", roster.name,
        )
        tracked = {}
        try:
            assert stalled.wait(10), f"did not get two stalled POSTs (CLI status: {proc.poll()})"
            assert proc.poll() is None, "CLI exited before SIGINT"
            track_children(proc.pid, tracked)
            assert len(tracked) == 2, f"expected two admitted worker processes, got {list(tracked)}"
            proc.send_signal(signal.SIGINT)
            # The server cannot finish either request until after these checks.
            stdout, stderr = proc.communicate(timeout=5)
            assert proc.returncode == 130, (proc.returncode, stdout, stderr)
            survivors = []
            for pid, start in tracked:
                identity = process_identity(pid)
                if identity is not None and identity[1] == start:
                    survivors.append(pid)
            assert not survivors, f"swarm did not kill and reap children: {survivors}"
            assert_receipts(stdout)
            assert fixture.posts == 2, f"unexpected POST count: {fixture.posts}"
            with lock:
                assert len(requests) == 2, f"expected exactly two POSTs, got {len(requests)}"
                assert all(sum(prompt in body for body in requests) == 1 for prompt in PROMPTS[:2]), requests
                assert not any(prompt in body for prompt in PROMPTS[2:] for body in requests), requests
        finally:
            try:
                if proc.poll() is None:
                    try:
                        # Also clean up any workers admitted on a failing test path.
                        track_children(proc.pid, tracked)
                    finally:
                        proc.kill()
            finally:
                try:
                    for fd in tracked.values():
                        try:
                            signal.pidfd_send_signal(fd, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        finally:
                            os.close(fd)
                    proc.wait(timeout=5)
                finally:
                    release.set()
                    proc.stdout.close()
                    proc.stderr.close()


def cancel_discovery(binary):
    started = Event()
    release = Event()
    with SwarmFixture(binary, lambda _body, _index: 'unexpected POST') as fixture:
        discovery = fixture.discovery

        def stall(_index):
            started.set()
            assert release.wait(10), 'discovery fixture release deadline expired'
            return discovery

        fixture.discovery = stall
        with fixture.popen('swarm', '--json', '--count=3', 'cancel before admission') as proc:
            try:
                assert started.wait(5), ('discovery was never contacted', proc.poll())
                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=5)
                assert (proc.returncode, stdout, stderr) == (130, b'', b'')
                assert (fixture.gets, fixture.posts) == (1, 0)
            finally:
                release.set()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    binary = Path(sys.argv[1] if len(sys.argv) > 1 else "./term-llm").resolve()
    main(binary)
    cancel_discovery(binary)
    print("swarm SIGINT cancellation and SIGTERM before admission passed")
