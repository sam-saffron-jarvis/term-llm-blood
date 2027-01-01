#!/usr/bin/env python3
"""Broken parent stdout stops a swarm and reaps every owned child:
python3 -B tests/swarm/test_swarm_broken_output.py ./term-llm.

Two members are admitted behind a loopback gate: the first is held until the
test closes the parent's stdout read end, then completes so its receipt write
must fail; the second stays blocked at the provider. The parent must exit
nonzero through its normal exit path (not a signal) within a bounded time and
leave no tracked child running. No live provider or account is used.
"""

import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from swarm_fixture import SELECTOR, SwarmFixture


PROMPT = "Hold one member while its peer completes"
COMPLETED = "COMPLETED-MEMBER-READY-TO-EMIT"
BLOCKED = "BLOCKED-MEMBER-MUST-NOT-COMPLETE"
ADMISSION_TIMEOUT = 12
EXIT_TIMEOUT = 10
REAP_TIMEOUT = 5
BLOCK_LIMIT = 30


def process_state(pid):
    """Return (state, ppid) from /proc/<pid>/stat, or None if it is gone."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    end = data.rfind(")")
    if end < 0:
        return None
    fields = data[end + 2:].split()
    if len(fields) < 2:
        return None
    try:
        ppid = int(fields[1])
    except ValueError:
        return None
    return fields[0], ppid


def descendants(root):
    """Collect pids descending from root using only /proc parent links."""
    by_parent = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        state = process_state(pid)
        if state is not None:
            by_parent.setdefault(state[1], []).append(pid)
    found = set()
    pending = [root]
    while pending:
        parent = pending.pop()
        for child in by_parent.get(parent, ()):
            if child not in found:
                found.add(child)
                pending.append(child)
    return found


def alive(pid):
    state = process_state(pid)
    return state is not None and state[0] not in ("Z", "X", "x")


def present(pid):
    return process_state(pid) is not None


def wait_gone(pids, timeout):
    """Wait up to timeout for every pid to leave procfs; return survivors."""
    pending = {pid for pid in pids if present(pid)}
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        time.sleep(0.02)
        pending = {pid for pid in pending if present(pid)}
    return pending


def run_case(binary):
    lock = threading.Lock()
    seen = []
    admitted = threading.Event()
    release_first = threading.Event()
    stop_peer = threading.Event()

    def reply(body, index):
        # Admission order is the arrival order of real Responses POSTs, not a
        # timing assumption: both handlers block until the test observes them.
        with lock:
            position = len(seen)
            seen.append(index)
            if position == 1:
                admitted.set()
        if position == 0:
            release_first.wait(BLOCK_LIMIT)
            return COMPLETED
        stop_peer.wait(BLOCK_LIMIT)
        return BLOCKED

    tracked = set()
    with SwarmFixture(binary, reply) as fx:
        stderr_path = fx.cwd / "broken-output.stderr"
        with open(stderr_path, "wb") as stderr_file:
            proc = fx.popen(
                "--config", str(fx.config), "swarm", "--count", "2", "--concurrency", "2",
                "--provider", SELECTOR, "--json", PROMPT,
                stdout=subprocess.PIPE, stderr=stderr_file,
            )
        try:
            assert admitted.wait(ADMISSION_TIMEOUT), (
                "swarm did not admit two members behind the gate",
                list(seen),
                proc.poll(),
            )
            with lock:
                assert len(seen) == 2, ("unexpected admission", list(seen))

            # Both admitted children are live and the first is ready to finish
            # as soon as its reply is released.
            tracked = descendants(proc.pid)
            assert len(tracked) >= 2, (
                "expected two live owned children",
                proc.pid,
                sorted(tracked),
            )

            assert proc.stdout is not None
            # Closing the read end makes the upcoming JSONL receipt write fail
            # with EPIPE while the peer remains blocked at its provider.
            proc.stdout.close()
            release_first.set()

            try:
                code = proc.wait(timeout=EXIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise AssertionError(
                    "swarm did not stop and reap after parent stdout closed")

            stderr = stderr_path.read_bytes() if stderr_path.exists() else b""

            assert code == 1, (
                "broken stdout must exit 1 through the normal exit path",
                code,
                stderr[-800:],
            )
            with lock:
                # The roster admits both members concurrently; there is no
                # queued member that could legitimately start before EPIPE.
                assert len(seen) == 2, (
                    "provider retried or admitted extra work after EPIPE",
                    list(seen),
                )

            survivors = wait_gone(tracked, REAP_TIMEOUT)
            assert not survivors, (
                "owned children survived broken parent stdout",
                sorted(survivors),
            )
        finally:
            release_first.set()
            stop_peer.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for pid in tracked:
                if alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
            if proc.stdout is not None and not proc.stdout.closed:
                proc.stdout.close()
            if proc.stderr is not None and not proc.stderr.closed:
                proc.stderr.close()


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    run_case(binary)
    print("OK: broken parent stdout exits nonzero and reaps blocked and completed peers")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
