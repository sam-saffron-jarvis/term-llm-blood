import math
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone

from memory_fixture import Lab


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        rows = {row[1]: row for row in db.execute(
            'SELECT id, content, agent, confidence, last_reinforced, '
            'created_at, reinforcement_count, compact_content, category, '
            'trigger_desc FROM memory_insights'
        )}
        indexed = {row[0] for row in db.execute(
            'SELECT rowid FROM memory_insights_fts '
            'WHERE memory_insights_fts MATCH ?', ('orchard',)
        )}
        return rows, indexed


with Lab(sys.argv[1]) as l:
    target, control, boundary = 'orchard target', 'orchard control', 'orchard boundary'
    for name, agent, confidence in ((target, 'alpha', '0.09375'),
                                    (control, 'beta', '0.05'),
                                    (boundary, 'alpha', '0.0625')):
        l.run('insights', 'add', '--content', name, '--category', 'workflow',
              '--confidence', confidence, agent=agent)

    # Both agents have stale insights; the boundary row stays fresh.
    old = datetime.now(timezone.utc) - timedelta(days=30)
    with closing(sqlite3.connect(l.path)) as db, db:
        db.execute('UPDATE memory_insights SET last_reinforced = ? '
                   'WHERE content IN (?, ?)',
                   (old.strftime('%Y-%m-%dT%H:%M:%SZ'), target, control))

    before = snapshot(l.path)
    rows, indexed = before
    assert set(rows) == {target, control, boundary}, before
    assert indexed == {row[0] for row in rows.values()}, before

    decay = ('insights', 'decay', '--half-life', '30')
    l.run(*decay, '--dry-run')
    assert snapshot(l.path) == before, 'dry-run decay changed rows or index'
    l.run(*decay)
    after_decay = snapshot(l.path)
    decayed, after_index = after_decay
    assert set(decayed) == set(rows) and after_index == indexed, after_decay
    assert decayed[control] == rows[control], after_decay
    assert decayed[boundary] == rows[boundary], after_decay
    original, updated = rows[target], decayed[target]
    assert original[:3] == updated[:3] and original[4:] == updated[4:], updated
    assert math.isclose(updated[3], original[3] / 2, abs_tol=0.0002), updated

    gc = ('insights', 'gc', '--min-confidence', '0.0625')
    l.run(*gc, '--dry-run')
    assert snapshot(l.path) == after_decay, 'dry-run gc changed rows or index'
    l.run(*gc)
    assert snapshot(l.path) == (
        {control: rows[control], boundary: rows[boundary]}, indexed - {original[0]}
    ), 'gc must remove only the target row and its index entry'
