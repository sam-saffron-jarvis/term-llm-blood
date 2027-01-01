import json
import sys

from memory_fixture import Lab


def show(l, path, content, *, go):
    text = l.run('fragments', 'show', path, '--no-path', go=go)
    assert text.splitlines() == content.splitlines(), (go, path, text)


def search(l, token, *, go, path=None):
    rows = json.loads(l.run('search', token, '--bm25-only', '--json', go=go))
    if path is None:
        assert rows == [], (go, token, rows)
    else:
        assert [(row['agent'], row['path']) for row in rows] == [('alpha', path)], (
            go, token, rows
        )
        assert token in rows[0]['snippet'], (go, token, rows)


with Lab(sys.argv[1]) as l:
    if not l.go:
        print('SKIP: Go CLI unavailable for memory exchange')
        sys.exit(0)

    for creator_go, name, before, after in (
        (True, 'from-go', 'amberfern', 'cedarlark'),
        (False, 'from-blood', 'cobaltberry', 'junipermoth'),
    ):
        editor_go = not creator_go
        path = f'fragments/demo/{name}.md'
        original = f'## Exchange note\n\nThe marker is {before}.'
        edited = f'## Exchange note\n\nThe marker is now {after}.'

        l.run('fragments', 'add', path, '--content', original, go=creator_go)
        show(l, path, original, go=editor_go)
        search(l, before, go=editor_go, path=path)

        l.run('fragments', 'update', path, '--content', edited, go=editor_go)
        for reader_go in (creator_go, editor_go):
            show(l, path, edited, go=reader_go)
            search(l, after, go=reader_go, path=path)
            search(l, before, go=reader_go)
