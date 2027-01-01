import json
import math
import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


def test_fts(lab):
    path = 'fragments/demo/a.md'
    original = '"Quartz-jay", (café): OR — an observer’s note.\nSecond line: #7!'
    revised = '"Amber-tern", (naïve): OR — a revised note.\nSecond line: #8!'
    old_query = '"quartz-jay" (café): OR'
    new_query = '"amber-tern" (naïve): OR'

    def search(query, agent='alpha'):
        hits = json.loads(lab.run('search', query, '--bm25-only', '--json', agent=agent))
        assert isinstance(hits, list), hits
        return hits

    def expect(query, agent, owners, punctuation):
        hits = search(query, agent)
        assert sorted((hit['agent'], hit['path']) for hit in hits) == [
            (owner, path) for owner in owners
        ], hits
        for hit in hits:
            assert type(hit['score']) in (int, float) and math.isfinite(hit['score']), hit
            snippet = hit['snippet'].replace('[', '').replace(']', '')
            assert punctuation in snippet, hit

    def postings(term):
        # MATCH exposes stale index entries even if the CLI join hides them.
        with closing(sqlite3.connect(lab.path)) as conn:
            return {rowid for (rowid,) in conn.execute(
                'SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?', (term,)
            )}

    lab.run('fragments', 'add', path, '--content', original)
    alpha, = postings('quartz')
    assert json.loads(lab.run('fragments', 'show', path, '--json'))['content'] == original
    lab.run('fragments', 'add', path, '--content', original, agent='beta')
    lab.run('fragments', 'add', 'fragments/demo/decoy.md', '--content',
            'Quartz agile jay café OR')
    beta, = postings('quartz + jay') - {alpha}
    expect(old_query, '', ['alpha', 'beta'], '"Quartz-jay", (café): OR')
    expect(old_query, 'alpha', ['alpha'], '"Quartz-jay", (café): OR')

    lab.run('fragments', 'update', path, '--content', revised)
    assert postings('quartz + jay') == {beta}
    assert postings('amber') == {alpha}
    assert json.loads(lab.run('fragments', 'show', path, '--json'))['content'] == revised
    assert search(old_query) == []
    expect(old_query, '', ['beta'], '"Quartz-jay", (café): OR')
    expect(new_query, 'alpha', ['alpha'], '"Amber-tern", (naïve): OR')
    assert search(new_query, 'beta') == []

    lab.run('fragments', 'delete', path)
    assert postings('amber') == set()
    assert search(new_query, '') == []
    expect(old_query, '', ['beta'], '"Quartz-jay", (café): OR')


with Lab(sys.argv[1]) as lab:
    test_fts(lab)
