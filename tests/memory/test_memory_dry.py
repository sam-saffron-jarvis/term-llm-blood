import sqlite3
import subprocess
import sys
from contextlib import closing

from memory_fixture import Lab


def snapshot(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("PRAGMA user_version").fetchone(), tuple(db.iterdump())


def reject(lab, label, *args, agent="alpha", stdin="", forbidden=()):
    # Lab.run returns stdout only; capture both streams without printing either.
    argv = [lab.binary, "memory", "--db", str(lab.path)]
    if agent:
        argv.extend(("--agent", agent))
    result = subprocess.run(
        argv + list(args), cwd=lab.root, env=lab.env, input=stdin,
        text=True, capture_output=True, timeout=15,
    )
    assert result.returncode > 0, (label, result.returncode)
    for stream, name in ((result.stdout, "stdout"), (result.stderr, "stderr")):
        assert not any(token in stream for token in forbidden), (label, name)


with Lab(sys.argv[1]) as l:
    existing = "fragments/demo/existing.md"
    new = "fragments/demo/new.md"
    stored = "SyntheticStoredMarker"
    proposed = "SyntheticProposedMarker"
    l.run("fragments", "add", existing, "--content", stored)
    baseline = snapshot(l.path)

    for op, path, flags, stdin in (
        ("update", existing, (), proposed + "\n"),
        ("delete", existing, (), ""),
        ("add", new, ("--content", proposed), ""),
    ):
        l.run("fragments", op, path, "--dry-run", *flags, stdin=stdin)
        assert snapshot(l.path) == baseline, f"dry-run {op} changed the database"

    hidden = (stored, proposed)
    for label, args, agent, stdin in (
        ("unknown subcommand", ("fragments", "unknown"), "alpha", ""),
        ("unknown flag", ("fragments", "add", new, "--content", proposed,
                          "--unknown-flag"), "alpha", ""),
        ("missing path", ("fragments", "delete"), "alpha", ""),
        ("extra path", ("fragments", "delete", existing, new), "alpha", ""),
        ("missing agent", ("fragments", "add", new, "--content", proposed), "", ""),
        ("blank content", ("fragments", "add", new), "alpha", " \t\n"),
        ("missing update target", ("fragments", "update", new), "alpha", proposed),
        ("missing dry update target", ("fragments", "update", new, "--dry-run"),
         "alpha", proposed),
    ):
        reject(l, label, *args, agent=agent, stdin=stdin, forbidden=hidden)
        assert snapshot(l.path) == baseline, f"{label} changed the database"
