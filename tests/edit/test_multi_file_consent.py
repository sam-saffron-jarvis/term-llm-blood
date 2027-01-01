#!/usr/bin/env python3
"""Check that one complete two-file PTY review governs both writes."""
import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


BEFORE = {'a.txt': b'first quiet line\n', 'b.txt': b'second quiet line\n'}
AFTER = {name: content.upper() for name, content in BEFORE.items()}
ARGS = ('--diff-format=replace', '-f', 'a.txt', '-f', 'b.txt', 'uppercase both')
REPLY = '\n'.join(
    f'[FILE: {name}]\n<<<<<<< SEARCH\n{content.decode()}'
    f'=======\n{AFTER[name].decode()}>>>>>>> REPLACE\n[/FILE]\n'
    for name, content in BEFORE.items()
)
PROMPT = b'Apply? y/n (Esc declines)'
PREVIEW = tuple(
    line
    for name, content in BEFORE.items()
    for line in (b'+++ ' + name.encode(), b'-' + content.rstrip(b'\n'),
                 b'+' + AFTER[name].rstrip(b'\n'))
)


def state(root):
    result = {}
    for name in BEFORE:
        path = root / name
        st = path.stat()
        result[name] = (path.read_bytes(), st.st_dev, st.st_ino, st.st_mode,
                        st.st_mtime_ns, st.st_ctime_ns)
    return result


def check_decision(exe, key, expected_status, expected_contents):
    with Fixture(exe, BEFORE, REPLY) as fx:
        old = state(fx.root)
        entries = sorted(fx.root.iterdir())
        with fx.pty(*ARGS, rows=60, cols=100) as cli:
            for line in PREVIEW:
                cli.expect(line)
            cli.expect(PROMPT)
            assert state(fx.root) == old, 'target changed before the decision'
            assert sorted(fx.root.iterdir()) == entries, 'unexpected review-time file'
            cli.send(key)  # Send exactly one fresh decision, never another key.
            status, output = cli.finish()

        assert status == expected_status, (key, status, output)
        assert output.count(b'Apply?') == 1, (key, output)
        # Require both diffs in argv order before the only approval prompt,
        # independently of how the fixture buffers terminal output.
        shown = output.split(PROMPT, 1)[0]
        for line in PREVIEW:
            _, found, shown = shown.partition(line)
            assert found, (key, line, output)
        assert len(fx.requests) == 1, len(fx.requests)
        assert sorted(fx.root.iterdir()) == entries, 'edit left a temporary file'
        assert {name: (fx.root / name).read_bytes() for name in BEFORE} == expected_contents
        if key == b'n':
            assert state(fx.root) == old, 'decline changed a target'


def check_combined_viewport(exe):
    # A single five-line patch fits in ten rows, but the two patches do not.
    with Fixture(exe, BEFORE, REPLY) as fx:
        old = state(fx.root)
        entries = sorted(fx.root.iterdir())
        with fx.pty(*ARGS, rows=10, cols=100) as cli:
            status, output = cli.finish()
        assert status == 1 and b'cannot show the complete edit' in output, (status, output)
        assert b'Apply?' not in output and b'+++ ' not in output, output
        assert len(fx.requests) == 1, fx.requests
        assert state(fx.root) == old and sorted(fx.root.iterdir()) == entries


def main():
    exe = Path(sys.argv[1]).resolve(strict=True)
    check_decision(exe, b'y', 0, AFTER)
    check_decision(exe, b'n', 2, BEFORE)
    check_combined_viewport(exe)
    print('OK: one two-file PTY prompt; approve writes both, decline writes neither, oversized review is refused')


if __name__ == '__main__':
    main()
