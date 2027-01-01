import json
import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    target = 'fragments/demo/a.md'
    sibling = 'fragments/demo/b.md'
    for agent, path in [('alpha', target), ('beta', target), ('alpha', sibling)]:
        l.run('fragments', 'add', path, '--content', f'Synthetic {agent}: {path}', agent=agent)

    later = (11, 'alpha', target, 'demo-later', 7, 10, '2026-01-02 00:00:00')
    earlier = (12, 'alpha', target, 'demo-earlier', 2, 4, '2026-01-01 00:00:00')
    same_time = (13, 'alpha', target, 'demo-same-time', 5, 6, '2026-01-01 00:00:00')
    other_agent = (21, 'beta', target, 'demo-beta', 1, 3, '2026-01-01 00:00:00')
    other_path = (31, 'alpha', sibling, 'demo-sibling', 4, 8, '2026-01-01 00:00:00')
    columns = 'id agent path session_id turn_start turn_end created_at'.split()
    with closing(sqlite3.connect(l.path)) as db, db:
        db.executemany(
            f'INSERT INTO memory_fragment_sources ({", ".join(columns)}) VALUES (?, ?, ?, ?, ?, ?, ?)',
            [later, earlier, same_time, other_agent, other_path],
        )
        peer_fragments = db.execute(
            'SELECT * FROM memory_fragments WHERE NOT (agent = ? AND path = ?) ORDER BY id',
            ('alpha', target),
        ).fetchall()
        assert len(peer_fragments) == 2, peer_fragments

    def check_sources(agent, path, *rows):
        actual = json.loads(l.run('fragments', 'sources', path, '--json', agent=agent))
        expected = [dict(zip(columns, (*row[:-1], row[-1].replace(' ', 'T') + 'Z'))) for row in rows]
        assert actual == expected, (actual, expected)

    check_sources('alpha', target, earlier, same_time, later)
    l.run('fragments', 'delete', target)
    l.run('fragments', 'sources', target, '--json', ok=False)

    with closing(sqlite3.connect(l.path)) as db:
        remaining = db.execute(
            f'SELECT {", ".join(columns)} FROM memory_fragment_sources ORDER BY id'
        ).fetchall()
        assert remaining == [other_agent, other_path], remaining
        fragments = db.execute('SELECT * FROM memory_fragments ORDER BY id').fetchall()
        assert fragments == peer_fragments, fragments

    check_sources('beta', target, other_agent)
    check_sources('alpha', sibling, other_path)
