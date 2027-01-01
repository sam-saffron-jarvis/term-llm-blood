#!/usr/bin/env python3
"""Run against the built CLI: python3 -B tests/mcp/test_manage_locking.py ./term-llm."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


BINARY = None


class McpCatalogLockTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="term-llm-a45-lock-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.env = {"PATH": os.defpath}
        for key in (
            "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
        ):
            directory = self.root / key.lower()
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)
        self.catalog = Path(self.env["XDG_CONFIG_HOME"]) / "term-llm" / "mcp.json"
        self.catalog.parent.mkdir(mode=0o700)
        self.lock = self.catalog.with_suffix(".json.lock")
        self.lock.touch(mode=0o600, exist_ok=False)
        self.command = str(self.root / "never-run-server")

    def publish(self, payload):
        pending = self.catalog.with_suffix(".fixture-next")
        pending.touch(mode=0o600, exist_ok=False)
        pending.write_text(json.dumps(payload), encoding="utf-8")
        pending.replace(self.catalog)

    def start(self, *args):
        proc = subprocess.Popen(
            [str(BINARY), "mcp", *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)

    def assert_waiting_for_unlock(self, proc, operation):
        # Wait for an exit event, not a sleep followed by a snapshot. The final
        # catalog assertion also requires every child to see the later publish.
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            return
        self.fail(f"{operation} exited {proc.returncode} while mcp.json.lock was held")

    def test_go_lock_gates_mutation_and_parallel_adds_do_not_lose_updates(self):
        old = {"command": self.command, "args": ["before-lock-update"]}
        new = {"command": self.command, "args": ["under-lock-update"]}
        seed = {"servers": {"retained": old}}
        self.publish(seed)
        before = self.catalog.read_bytes()
        names = [f"parallel-{i}" for i in range(6)]

        with self.lock.open("r+b") as lock:
            # Same persistent file and exclusive flock as Go's UpdateConfigAtPath.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_stat = os.fstat(lock.fileno())
            adds = {name: self.start("add", name, "--", self.command, name) for name in names}
            remove = self.start("remove", "late-target")
            self.assert_waiting_for_unlock(adds[names[0]], "add")
            self.assert_waiting_for_unlock(remove, "remove")
            self.assertEqual(self.catalog.read_bytes(), before)

            # Publish a cooperative writer's change under the lock. A remover
            # that read before acquiring it would not find late-target at all.
            self.publish({"servers": {"retained": new, "late-target": old}})
            fcntl.flock(lock, fcntl.LOCK_UN)

            deadline = time.monotonic() + 15
            for operation, proc in [*adds.items(), ("remove", remove)]:
                try:
                    proc.communicate(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    self.fail(f"{operation} did not finish after unlocking")
                self.assertEqual(proc.returncode, 0, operation)

            current_lock = self.lock.stat()
            self.assertEqual(
                (current_lock.st_dev, current_lock.st_ino),
                (lock_stat.st_dev, lock_stat.st_ino),
            )
            expected = {"retained": new}
            expected.update({name: {"command": self.command, "args": [name]} for name in names})
            self.assertEqual(json.loads(self.catalog.read_text(encoding="utf-8")), {"servers": expected})


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} TERM_LLM_BINARY")
    BINARY = Path(sys.argv.pop()).resolve(strict=True)
    unittest.main()
