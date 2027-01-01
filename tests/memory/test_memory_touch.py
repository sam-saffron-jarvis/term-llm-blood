import json
import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


def access_state(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return {
            (agent, fragment): (count, accessed)
            for agent, fragment, count, accessed in db.execute(
                "SELECT agent, path, access_count, accessed_at FROM memory_fragments"
            )
        }


with Lab(sys.argv[1]) as l:
    matches = {"fragments/demo/a.md", "fragments/demo/b.md"}
    other = "fragments/demo/c.md"
    # Identical paths in both scopes catch updates keyed by path alone.
    for agent in ("alpha", "beta"):
        for path in sorted(matches):
            l.run("fragments", "add", path, "--content", "quartz sample", agent=agent)
    l.run("fragments", "add", other, "--content", "basalt sample")

    baseline = access_state(l.path)
    assert set(baseline) == {
        (agent, path) for agent in ("alpha", "beta") for path in matches
    } | {("alpha", other)}, baseline

    query = ("search", "quartz", "--json", "--bm25-only")
    rows = json.loads(l.run(*query, "--limit", "2"))
    assert len(rows) == 2 and {
        (row["agent"], row["path"]) for row in rows
    } == {("alpha", path) for path in matches}, rows
    assert access_state(l.path) == baseline, "default search changed access metadata"

    rows = json.loads(l.run(*query, "--limit", "1", "--touch"))
    assert len(rows) == 1, rows
    hit = rows[0]["agent"], rows[0]["path"]
    assert hit[0] == "alpha" and hit[1] in matches, rows
    after = access_state(l.path)
    assert set(after) == set(baseline), after
    for key, (count, accessed) in baseline.items():
        if key == hit:
            assert after[key][0] == count + 1, (key, after[key])
            assert after[key][1] and after[key][1] != accessed, (key, after[key])
        else:
            assert after[key] == (count, accessed), (key, after[key])
