#!/usr/bin/env python3
"""Swarm manifest path safety: unsafe explicit roster paths never reach a provider.

Run with python3 -B tests/swarm/test_swarm_manifest_path.py ./term-llm.

Every fixture file lives under the loopback fixture's temporary tree. The
negative invocations run before the ordinary relative control in the same
fixture, so the zero discovery/POST counters cannot be vacuous: the control
afterwards proves the synthetic server was live and received exactly one
discovery and one Responses POST. Prompt rejection is bounded by subprocess
deadlines rather than sleeps.
"""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from swarm_fixture import MODEL, SELECTOR, SwarmFixture


EXE = str(Path(sys.argv[1]).resolve())
REPLY = "manifest-path-control"
ROSTER = (
    'export default {"agents":[{"agent":"developer",'
    '"prompt":"Manifest path control"}]};\n'
)
MAX_ROSTER = 64 * 1024
REJECT_TIMEOUT = 8
CONTROL_TIMEOUT = 12
MAX_DIAGNOSTIC = 4096

PATH_HINTS = {
    "fifo": ("manifest", "fifo", "pipe", "regular", "named"),
    "symlink file": ("manifest", "symlink", "link", "regular", "nofollow"),
    "hardlink": ("manifest", "link", "hardlink", "regular", "nlink"),
    "symlink ancestor": (
        "manifest", "symlink", "link", "ancestor", "component", "path",
    ),
    "dotdot": (
        "manifest", "..", "escape", "traversal", "path", "relative", "parent",
    ),
    "oversize": (
        "manifest", "64", "size", "large", "limit", "exceed", "big",
    ),
}
FORBIDDEN_DIAGNOSTICS = ("traceback", "panic", "segmentation", "stack trace")


def write_roster(path, source=ROSTER):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    path.chmod(0o600)
    return path


def run_swarm(fx, label, *args, timeout):
    try:
        return fx.run("swarm", *args, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(
            f"{label}: swarm did not finish within {timeout}s"
        ) from exc


def assert_rejected(fx, label, result, hints):
    assert result.returncode == 1, (
        label, "exit", result.returncode, result.stdout[-300:],
        result.stderr[-300:],
    )
    assert result.stdout == b"", (label, "unexpected receipt", result.stdout[-300:])
    err = result.stderr
    assert err.strip(), (label, "missing diagnostic")
    assert len(err) <= MAX_DIAGNOSTIC, (label, "oversized diagnostic", len(err))
    text = err.decode("utf-8", "replace").lower()
    for bad in FORBIDDEN_DIAGNOSTICS:
        assert bad not in text, (label, bad, text)
    assert any(hint in text for hint in (*hints, "roster")), (
        label, "unhelpful diagnostic", text,
    )
    assert fx.gets == 0, (label, "discovery requested", fx.gets)
    assert fx.posts == 0, (label, "provider POST sent", fx.posts)
    assert fx.requests == [], (label, "provider request recorded", fx.requests)
    assert fx.active == 0, (label, "active provider request", fx.active)


def reject_fifo(fx, cwd):
    fifo = cwd / "fifo-roster.js"
    os.mkfifo(fifo, 0o600)
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode), fifo
    result = run_swarm(
        fx, "fifo", "--json", fifo.name, timeout=REJECT_TIMEOUT,
    )
    assert_rejected(fx, "fifo", result, PATH_HINTS["fifo"])


def reject_symlink_file(fx, cwd):
    target = write_roster(cwd / "linked-target.js")
    link = cwd / "linked-file.js"
    os.symlink(target.name, link)
    assert stat.S_ISLNK(os.lstat(link).st_mode), link
    result = run_swarm(
        fx, "symlink file", "--json", link.name, timeout=REJECT_TIMEOUT,
    )
    assert_rejected(fx, "symlink file", result, PATH_HINTS["symlink file"])
    assert target.read_bytes() == ROSTER.encode("utf-8"), target


def reject_hardlink_file(fx, cwd):
    target = write_roster(cwd / "hard-target.js")
    hard = cwd / "hard-file.js"
    os.link(target, hard)
    assert os.lstat(hard).st_nlink == 2, hard
    result = run_swarm(
        fx, "hardlink file", "--json", hard.name, timeout=REJECT_TIMEOUT,
    )
    assert_rejected(fx, "hardlink file", result, PATH_HINTS["hardlink"])
    assert target.read_bytes() == ROSTER.encode("utf-8"), target


def reject_symlink_ancestor(fx, cwd):
    real_dir = write_roster(cwd / "real-dir" / "roster.js").parent
    alias = cwd / "linked-dir"
    os.symlink(real_dir.name, alias)
    assert stat.S_ISLNK(os.lstat(alias).st_mode), alias
    result = run_swarm(
        fx, "symlink ancestor", "--json", f"{alias.name}/roster.js",
        timeout=REJECT_TIMEOUT,
    )
    assert_rejected(
        fx, "symlink ancestor", result, PATH_HINTS["symlink ancestor"],
    )


def reject_dotdot_escape(fx, root, cwd):
    parent = cwd.parent
    if parent == root or root in parent.parents:
        escape = write_roster(parent / "escape-roster.js")
        relative = f"../{escape.name}"
    else:
        # The fixture cwd is its own temporary root; keep the escape target
        # inside that tree while still passing a real '..' component.
        escape = write_roster(cwd / "escape-roster.js")
        nested = cwd / "nested"
        nested.mkdir(exist_ok=True)
        relative = f"{nested.name}/../{escape.name}"
    assert ".." in relative.split("/"), relative
    result = run_swarm(
        fx, "dotdot escape", "--json", relative, timeout=REJECT_TIMEOUT,
    )
    assert_rejected(fx, "dotdot escape", result, PATH_HINTS["dotdot"])
    assert escape.read_bytes() == ROSTER.encode("utf-8"), escape


def reject_oversized(fx, cwd):
    payload = ROSTER.encode("utf-8")
    payload += b" " * (MAX_ROSTER + 1 - len(payload))
    assert len(payload) == MAX_ROSTER + 1, len(payload)
    big = cwd / "oversized-roster.js"
    big.write_bytes(payload)
    big.chmod(0o600)
    result = run_swarm(
        fx, "oversized", "--json", big.name, timeout=REJECT_TIMEOUT,
    )
    assert_rejected(fx, "oversized", result, PATH_HINTS["oversize"])


def accept_relative_control(fx, cwd):
    write_roster(cwd / "roster.js")
    result = run_swarm(
        fx, "relative control", "--json", "--provider", SELECTOR, "roster.js",
        timeout=CONTROL_TIMEOUT,
    )
    assert result.returncode == 0, (
        "relative control", result.returncode, result.stdout[-400:],
        result.stderr[-400:],
    )
    assert result.stderr == b"", ("relative control", result.stderr[-400:])
    assert result.stdout.endswith(b"\n"), result.stdout[-400:]
    lines = result.stdout.splitlines()
    assert len(lines) == 1, ("relative control", lines)
    receipt = json.loads(lines[0])
    assert {"id", "agent", "provider", "model", "output"} <= set(receipt), receipt
    assert receipt["id"] == "w01", receipt
    assert receipt["agent"] == "developer", receipt
    assert receipt["provider"] == "chatgpt", receipt
    assert receipt["model"] == MODEL, receipt
    assert receipt["output"] == REPLY, receipt
    assert not receipt.get("error"), receipt
    assert fx.gets == 1, ("relative control discovery count", fx.gets)
    assert fx.posts == 1, ("relative control POST count", fx.posts)
    assert len(fx.requests) == 1, ("relative control", fx.requests)
    assert fx.active == 0, ("relative control active", fx.active)


def main():
    with SwarmFixture(EXE, lambda body, index: REPLY) as fx:
        root = Path(fx.root).resolve()
        cwd = Path(fx.cwd).resolve()
        assert root == cwd or root in cwd.parents, (root, cwd)

        reject_fifo(fx, cwd)
        reject_symlink_file(fx, cwd)
        reject_hardlink_file(fx, cwd)
        reject_symlink_ancestor(fx, cwd)
        reject_dotdot_escape(fx, root, cwd)
        reject_oversized(fx, cwd)
        assert fx.gets == 0 and fx.posts == 0 and fx.requests == [], (
            "rejected manifest paths reached the provider",
            fx.gets, fx.posts, fx.requests,
        )

        accept_relative_control(fx, cwd)

    print(
        "OK: FIFO, symlink file, hardlink, symlink ancestor, .. escape and "
        "oversized roster are rejected before discovery; relative control works"
    )


if __name__ == "__main__":
    main()
