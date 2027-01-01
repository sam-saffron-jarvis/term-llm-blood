import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    old = "fragments/demo/old-match.md"
    older = "fragments/demo/older-match.md"
    newer = "fragments/demo/newer-match.md"
    other = "fragments/demo/unrelated.md"
    # Beta shares Alpha's newest matching path, but has a newer timestamp.
    rows = [
        ("alpha", newer, timedelta(hours=1)),
        ("alpha", other, timedelta(minutes=15)),
        ("beta", newer, timedelta(minutes=30)),
        ("alpha", old, timedelta(days=7)),
        ("alpha", older, timedelta(hours=2)),
    ]
    for agent, path, _ in rows:
        l.run("fragments", "add", path, "--content", f"Sample for {agent}", agent=agent)

    # Backdate the CLI-created rows without sleeping or relying on insert order.
    now = datetime.now(timezone.utc)
    sql = "UPDATE memory_fragments SET created_at = ?, updated_at = ? WHERE agent = ? AND path = ?"
    with closing(sqlite3.connect(l.path)) as db, db:
        for agent, path, age in reversed(rows):
            stamp = (now - age).isoformat(timespec="seconds")
            updated = db.execute(sql, (stamp, stamp, agent, path))
            assert updated.rowcount == 1

    def listed(*flags, agent="alpha"):
        result = json.loads(l.run("fragments", "list", "--json", *flags, agent=agent))
        assert isinstance(result, list), result
        return [(row["agent"], row["path"]) for row in result]

    match = ("--filter-path", "match.md")
    recent = ("--since", "24h")
    assert listed() == [("alpha", other), ("alpha", newer), ("alpha", older), ("alpha", old)]
    assert listed(*match, "--limit", "0") == [("alpha", newer), ("alpha", older), ("alpha", old)]
    assert listed(*recent) == [("alpha", other), ("alpha", newer), ("alpha", older)]
    assert listed(*match, *recent) == [("alpha", newer), ("alpha", older)]
    assert listed(*match, *recent, "--limit", "1") == [("alpha", newer)]
    assert listed(*match, *recent, "--limit", "1", agent="beta") == [("beta", newer)]
    assert listed(*match, *recent, "--limit", "2", agent="") == [("beta", newer), ("alpha", newer)]
    assert listed("--filter-path", "no-such-path") == []
