import math
import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        row, = db.execute(
            "SELECT id, agent, content, compact_content, category, trigger_desc, "
            "confidence, reinforcement_count, created_at FROM memory_insights"
        ).fetchall()
        matches = {
            token: db.execute(
                "SELECT rowid FROM memory_insights_fts WHERE memory_insights_fts MATCH ?",
                (token,),
            ).fetchall()
            for token in ("alderstone", "birchglass", "cedarframe")
        }
        return row, matches


with Lab(sys.argv[1]) as l:
    if l.go:
        old = "Always label the alderstone sample."
        new = "Always label the birchglass sample."
        compact = "Label samples first"
        category = "workflow"
        trigger = "During cedarframe review"
        l.run("insights", "add", "--content", old, "--compact", compact,
              "--category", category, "--trigger", trigger, "--confidence", "0.4",
              go=True)
        before, matches = snapshot(l.path)
        ident, _, _, _, _, _, confidence, count, created = before
        assert before[1:6] == ("alpha", old, compact, category, trigger), before
        assert math.isclose(confidence, 0.4) and count == 1, before
        hit = [(ident,)]
        assert matches == {"alderstone": hit, "birchglass": [], "cedarframe": hit}, matches

        l.run("insights", "reinforce", str(ident))
        reinforced, after_reinforce = snapshot(l.path)
        assert reinforced[:6] == before[:6] and reinforced[8] == created, reinforced
        assert math.isclose(reinforced[6], 0.52) and reinforced[7] == 2, reinforced
        assert after_reinforce == matches, after_reinforce

        l.run("insights", "update", str(ident), "--content", new)
        updated, matches = snapshot(l.path)
        assert updated == (ident, "alpha", new, *reinforced[3:]), updated
        assert matches == {"alderstone": [], "birchglass": hit, "cedarframe": hit}, matches

        listed = l.run("insights", "list", go=True)
        assert compact in listed, listed
        found = l.run("insights", "search", "birchglass", go=True)
        assert new in found, found
        stale = l.run("insights", "search", "alderstone", go=True)
        assert new not in stale and old not in stale, stale
