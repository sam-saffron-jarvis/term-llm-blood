import json
import sqlite3
import sys

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    path = 'fragments/demo/a.md'
    original = {'alpha': 'Alpha original synthetic note',
                'beta': 'Beta original synthetic note'}

    def show(selector, agent):
        row = json.loads(l.run('fragments', 'show', str(selector), '--json', agent=agent))
        assert row['agent'] == agent, row
        assert row['path'] == path, row
        return row['content']

    def stored():
        with sqlite3.connect(l.path) as db:
            return db.execute(
                'SELECT rowid, agent, content FROM memory_fragments WHERE path = ? ORDER BY agent',
                (path,),
            ).fetchall()

    for agent, content in original.items():
        l.run('fragments', 'add', path, '--content', content, agent=agent)

    before = stored()
    assert [(agent, content) for _, agent, content in before] == list(original.items()), before
    ids = {agent: rowid for rowid, agent, _ in before}
    assert ids['alpha'] != ids['beta'], ids
    l.run('fragments', 'show', path, '--json', agent='', ok=False)
    for agent, other in (('alpha', 'beta'), ('beta', 'alpha')):
        assert show(path, agent) == original[agent]
        assert show(ids[agent], agent) == original[agent]
        denied = l.run('fragments', 'show', str(ids[other]), '--json', agent=agent, ok=False)
        assert original[other] not in denied, denied

    l.run('fragments', 'update', path, '--content', 'Unscoped update must fail', agent='', ok=False)
    assert stored() == before
    expected = original.copy()
    for agent, other in (('alpha', 'beta'), ('beta', 'alpha')):
        expected[agent] = f'Updated synthetic note for {agent}'
        l.run('fragments', 'update', path, '--content', expected[agent], agent=agent)
        assert show(path, agent) == expected[agent]
        assert show(path, other) == expected[other]
        assert stored() == [(ids[name], name, content) for name, content in expected.items()]
