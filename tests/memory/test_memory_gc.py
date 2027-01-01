import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


def snapshot(db):
    return db.execute("SELECT * FROM memory_fragments ORDER BY agent, path").fetchall()


with Lab(sys.argv[1]) as l:
    low = "fragments/demo/low.md"
    pinned = "fragments/demo/pinned.md"
    boundary = "fragments/demo/boundary.md"
    stale = "fragments/demo/stale.md"
    for agent, path in (
        ("alpha", low), ("alpha", pinned), ("alpha", boundary),
        ("alpha", stale), ("beta", low),
    ):
        l.run("fragments", "add", path, "--content", "Synthetic GC fixture", agent=agent)

    with closing(sqlite3.connect(l.path)) as db:
        with db:
            db.executemany(
                "UPDATE memory_fragments SET decay_score = ?, pinned = ? "
                "WHERE agent = ? AND path = ?",
                [(0.04, 0, "alpha", low), (0.04, 1, "alpha", pinned),
                 (0.05, 0, "alpha", boundary), (0.04, 0, "beta", low)],
            )
            db.execute(
                "UPDATE memory_fragments SET created_at = ?, updated_at = ?, accessed_at = NULL "
                "WHERE agent = ? AND path = ?",
                ("2000-01-01T00:00:00Z", "2000-01-01T00:00:00Z", "alpha", stale),
            )
        db.row_factory = sqlite3.Row
        before = snapshot(db)
        assert len(before) == 5, before

        l.run("fragments", "gc")
        assert snapshot(db) == before, "stored-score GC preview changed fragments"

        l.run("fragments", "gc", "--delete")
        expected = [r for r in before if (r["agent"], r["path"]) != ("alpha", low)]
        assert len(expected) == 4
        actual = snapshot(db)
        assert actual == expected, [(r["agent"], r["path"], r["decay_score"]) for r in actual]
