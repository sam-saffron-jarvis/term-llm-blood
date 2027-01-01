import json
import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    def sql(query, *params):
        with closing(sqlite3.connect(l.path)) as db:
            return db.execute(query, params).fetchall()

    def rows():
        return sql('SELECT id, agent, content, confidence, reinforcement_count '
                   'FROM memory_insights ORDER BY agent')

    def listed(agent):
        output = l.run('insights', 'list', '--json', agent=agent)
        return sorted(next(value for key, value in row.items() if key.lower() == 'id')
                      for row in json.loads(output))

    def indexed(term):
        return sql('SELECT rowid FROM memory_insights_fts '
                   'WHERE memory_insights_fts MATCH ?', term)

    original = "Check the sample's checksum."
    revised = 'Validate the fingerprint before reporting.'
    other = 'Label the control sample.'
    l.run('insights', 'add', '--content', original)
    l.run('insights', 'add', '--content', other, agent='beta')
    initial = rows()
    alpha, beta = initial
    assert alpha[1:] == ('alpha', original, 0.5, 1), initial
    assert beta[1:] == ('beta', other, 0.5, 1), initial
    aid, bid = alpha[0], beta[0]
    target = str(aid)
    assert listed('alpha') == [aid]
    assert listed('beta') == [bid]
    assert listed('') == sorted([aid, bid])
    assert indexed('checksum') == [(aid,)]

    for op, args in [('reinforce', ()), ('update', ('--content', revised)), ('delete', ())]:
        for agent in ('beta', ''):
            l.run('insights', op, target, *args, agent=agent, ok=False)
            assert rows() == initial, (op, agent, rows())

    l.run('insights', 'reinforce', target)
    reinforced = rows()
    assert reinforced[0][:3] == alpha[:3], reinforced
    assert abs(reinforced[0][3] - 0.6) < 1e-9, reinforced
    assert reinforced[0][4] == 2 and reinforced[1] == beta, reinforced

    l.run('insights', 'update', target, '--content', revised)
    assert rows() == [(aid, 'alpha', revised, *reinforced[0][3:]), beta]
    assert indexed('checksum') == []
    assert indexed('fingerprint') == [(aid,)]

    l.run('insights', 'delete', target)
    assert rows() == [beta]
    assert indexed('fingerprint') == []
    assert listed('alpha') == []
    assert listed('') == [bid]
