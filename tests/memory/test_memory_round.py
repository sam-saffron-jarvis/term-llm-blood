import json
import sys

from memory_fixture import Lab


def main():
    path = 'fragments/demo/a.md'
    original = 'First line: café\n\n  第二行: 🧪\n'
    updated = 'Revised: naïve\n最後の行'

    with Lab(sys.argv[1]) as l:
        def read_fragment():
            return json.loads(l.run('fragments', 'show', path, '--json'))

        l.run('fragments', 'add', path, stdin=original)
        assert l.path.is_file(), 'add did not create a durable database'

        # Each run starts a fresh process against the same database.
        created = read_fragment()
        assert (created['agent'], created['path'], created['content']) == (
            'alpha', path, original,
        ), created

        l.run('fragments', 'add', path, '--content', 'replacement', ok=False)
        assert read_fragment()['content'] == original, 'duplicate changed content'
        rows = json.loads(l.run('fragments', 'list', '--json'))
        assert [row['path'] for row in rows] == [path], rows

        assert path in l.run('fragments', 'show', path)
        body = l.run('fragments', 'show', path, '--no-path')
        assert body == original, repr(body)

        l.run('fragments', 'update', path, '--content', updated)
        assert read_fragment()['content'] == updated, 'update did not persist'

        l.run('fragments', 'delete', path)
        l.run('fragments', 'show', path, '--json', ok=False)
        assert json.loads(l.run('fragments', 'list', '--json')) == []


if __name__ == '__main__':
    main()
