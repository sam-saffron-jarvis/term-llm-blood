#!/usr/bin/env python3
"""Check image saving against the loopback fixture: python3 -B tests/image/test_image_save.py ./term-llm."""

import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from image_driver import Image, PNG


PROMPT = 'A ../Blue__square!'
SAVE_OPTIONS = ('--no-display', '--no-clipboard')
SAVED = b'Saved to: '
EXISTING = b'keep this existing file\x00\xff\n'


def saved_path(h, result):
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert result.stdout == b'', result.stdout
    lines = [line[len(SAVED):] for line in result.stderr.splitlines() if line.startswith(SAVED)]
    assert len(lines) == 1 and lines[0], result.stderr
    return h.root / Path(os.fsdecode(lines[0]))


def assert_failed(result):
    assert result.returncode > 0, (result.returncode, result.stderr)
    assert result.stdout == b'', result.stdout
    assert SAVED not in result.stderr, result.stderr


def test_default_name_and_collision():
    with Image() as h:
        directory = h.root / 'Pictures' / 'term-llm'
        env = {'TZ': 'UTC'}
        first = saved_path(h, h.run(PROMPT, *SAVE_OPTIONS, env=env))
        assert first.parent == directory, first
        name = re.fullmatch(r'([0-9]{8}-[0-9]{6})-a_blue_square\.png', first.name)
        assert name, first.name
        assert first.read_bytes() == PNG, first
        assert len(h.posts) == 1, len(h.posts)

        # Occupy the unsuffixed name at every nearby timestamp, so even crossing
        # a second boundary between runs exercises collision handling.
        stamp = datetime.strptime(name[1], '%Y%m%d-%H%M%S')
        occupied = set()
        for offset in range(-20, 21):
            candidate = (stamp + timedelta(seconds=offset)).strftime('%Y%m%d-%H%M%S')
            path = directory / f'{candidate}-a_blue_square.png'
            path.write_bytes(EXISTING)
            occupied.add(path)

        second = saved_path(h, h.run(PROMPT, *SAVE_OPTIONS, env=env))
        assert second.parent == directory and second not in occupied, second
        assert re.fullmatch(r'[a-zA-Z0-9_-]+\.png', second.name), second.name
        assert any(second.stem.startswith(path.stem) for path in occupied), second
        assert second.read_bytes() == PNG, second
        for path in occupied:
            assert path.read_bytes() == EXISTING, path
        assert set(directory.iterdir()) == occupied | {second}, second
        assert len(h.posts) == 2, len(h.posts)


def test_explicit_replacement():
    with Image() as h:
        output = h.root / 'chosen name.png'
        output.write_bytes(EXISTING)
        result = h.run(PROMPT, *SAVE_OPTIONS, '-o', output.name)
        assert saved_path(h, result) == output
        assert output.read_bytes() == PNG, output
        assert len(h.posts) == 1, len(h.posts)
        assert not (h.root / 'Pictures' / 'term-llm').exists()


def test_invalid_parent_before_post():
    for parent_exists in (False, True):
        with Image() as h:
            parent = h.root / 'invalid-parent'
            if parent_exists:
                parent.write_bytes(EXISTING)
            result = h.run(PROMPT, *SAVE_OPTIONS, '-o', str(parent / 'result.png'))
            assert_failed(result)
            assert not h.paths and not h.posts, h.paths
            if parent_exists:
                assert parent.read_bytes() == EXISTING, parent
            else:
                assert not parent.exists(), parent


def test_failed_generation_preserves_existing_file():
    for status, data in ((500, PNG), (200, b'not an image')):
        with Image() as h:
            output = h.root / 'keep.png'
            output.write_bytes(EXISTING)
            h.status = status
            h.data = data
            result = h.run(PROMPT, *SAVE_OPTIONS, '-o', output.name)
            assert_failed(result)
            assert len(h.posts) == 1, (status, len(h.posts))
            assert output.read_bytes() == EXISTING, (status, output)


if __name__ == '__main__':
    test_default_name_and_collision()
    test_explicit_replacement()
    test_invalid_parent_before_post()
    test_failed_generation_preserves_existing_file()
    print('OK: image saves uniquely, replaces explicit outputs, and preserves files on failure')
