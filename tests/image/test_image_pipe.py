#!/usr/bin/env python3
"""Run with python3 -B tests/image/test_image_pipe.py ./term-llm."""

import sys

from image_driver import Image, PNG


def run_pipe(h, *args, stdin=b''):
    # Stub clipboard helpers so even a regressed binary cannot run the real
    # helpers. Force Kitty so an unknown terminal cannot mask a display bug.
    bin_dir = h.root / 'pipe-test-bin'
    bin_dir.mkdir()
    marker = bin_dir / 'clipboard-called'
    for name in ('wl-copy', 'xclip', 'xsel', 'pbcopy'):
        helper = bin_dir / name
        helper.write_text(
            f'#!{sys.executable}\n'
            f'with open({str(marker)!r}, "w") as f:\n'
            '    f.write("called")\n',
            encoding='utf-8',
        )
        helper.chmod(0o755)
    r = h.run(
        *args,
        stdin=stdin,
        env={
            'PATH': str(bin_dir),
            'TERM_LLM_IMAGE_PROTOCOL': 'kitty',
            'DISPLAY': ':899',
            'WAYLAND_DISPLAY': 'pipe-fixture-wayland',
            'XDG_RUNTIME_DIR': str(h.root),
        },
    )
    assert not marker.exists(), 'clipboard helper ran with piped output'
    assert b'\x1b' not in r.stderr, r.stderr
    return r


def assert_prompt(h, expected):
    assert len(h.posts) == 1, len(h.posts)
    assert h.posts[0].get('prompt') == expected, h.posts[0].get('prompt')


def assert_not_saved(h):
    assert not (h.root / '-').exists()
    assert not list((h.root / 'Pictures' / 'term-llm').glob('*'))


def check_raw_stdout():
    with Image() as h:
        r = run_pipe(h, '-o', '-', stdin='  Coloured glass café\n'.encode('utf-8'))
        assert r.returncode == 0, r.stderr
        assert r.stdout == PNG, r.stdout
        assert b'Saved to:' not in r.stderr, r.stderr
        assert_not_saved(h)
        assert_prompt(h, 'Coloured glass café')


def check_raw_no_save_and_separator():
    with Image() as h:
        r = run_pipe(h, '--no-save', '-o', '-', '--', '--help', '-o', 'literal.png')
        assert r.returncode == 0, r.stderr
        assert r.stdout == PNG, r.stdout
        assert b'Saved to:' not in r.stderr, r.stderr
        assert not (h.root / 'literal.png').exists()
        assert_not_saved(h)
        assert_prompt(h, '--help -o literal.png')


def check_no_save_without_output():
    with Image() as h:
        r = run_pipe(h, 'a cedar tree', '--no-save')
        assert r.returncode != 0
        assert r.stdout == b'', r.stdout
        assert b'Saved to:' not in r.stderr, r.stderr
        assert not h.posts, len(h.posts)
        assert_not_saved(h)


def check_piped_file_output(*flags):
    with Image() as h:
        r = run_pipe(
            h, 'red', *flags, '-o', 'pipe.png', 'birch',
            stdin=b'not part of the prompt\n',
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout == b'', r.stdout  # no display, OSC 52, or status
        assert b'Saved to:' in r.stderr, r.stderr
        assert (h.root / 'pipe.png').read_bytes() == PNG
        assert_not_saved(h)
        assert_prompt(h, 'red birch')


if __name__ == '__main__':
    check_raw_stdout()
    check_raw_no_save_and_separator()
    check_no_save_without_output()
    check_piped_file_output()
    check_piped_file_output('--no-save')
    print('OK: image pipes preserve exact bytes, parse prompts and options, and skip terminal side effects')
