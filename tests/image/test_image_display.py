#!/usr/bin/env python3
"""Run with python3 -B tests/image/test_image_display.py ./blood-cli."""

import base64
import os
import re

from image_driver import Image, PNG


OSC_FILE = re.compile(rb'\x1b\]1337;File=([^:\x07\x1b]*):([A-Za-z0-9+/=]+)(?:\x07|\x1b\\)')
SIXEL_START = re.compile(rb'\x1bP[0-9;]*q')
SIXEL_FRAME = re.compile(rb'\x1bP[0-9;]*q[ -~]+\x1b\\')
TRUECOLOR = re.compile(
    rb'\x1b\[(?:[0-9]+;)*(?:38|48)'
    rb'(?:;2;[0-9]+;[0-9]+;[0-9]+|:2::?[0-9]+:[0-9]+:[0-9]+)m'
)


def graphics(data):
    return {name for name, present in (
        ('iterm', b'\x1b]1337;File=' in data),
        ('sixel', SIXEL_START.search(data)),
        ('ansi', TRUECOLOR.search(data)),
        ('kitty', b'\x1b_G' in data),
    ) if present}


def check(label, expected, **overrides):
    # Do not let a parent terminal or protocol override pick the renderer.
    env = dict(TERM='xterm-256color', TERM_PROGRAM='', LC_TERMINAL='',
               KITTY_WINDOW_ID='', TMUX='', STY='', ZELLIJ='', ZELLIJ_SESSION_NAME='', TERM_LLM_IMAGE_PROTOCOL='')
    env.update(overrides)
    with Image() as h:
        path = h.root / 'preview.png'
        result = h.run('draw a blue square', '-o', str(path), '--no-clipboard',
                       '--no-spinner', tty=True, env=env)
        assert result.returncode == 0, (label, result.returncode, result.stderr)
        assert len(h.posts) == 1, label
        assert path.read_bytes() == PNG, label
        assert b'Saved to: ' + os.fsencode(path) in result.stderr, (label, result.stderr)
        assert not graphics(result.stderr), (label, 'graphics on stderr')

        stdout = result.stdout
        wanted = {expected} if expected else set()
        assert graphics(stdout) == wanted, (label, graphics(stdout), wanted)
        assert PNG[:4] not in stdout, (label, 'raw image on PTY')
        if expected == 'iterm':
            frame = OSC_FILE.search(stdout)
            assert frame is not None, (label, 'incomplete OSC File')
            assert b'inline=1' in frame[1].split(b';'), (label, frame[1])
            assert base64.b64decode(frame[2], validate=True) == PNG, label
        elif expected == 'sixel':
            assert SIXEL_FRAME.search(stdout), (label, 'incomplete Sixel frame')
        elif expected is None:
            assert stdout.strip() in (b'', os.fsencode(path)), (label, 'non-path output')


def main():
    check('iTerm2', 'iterm', TERM_PROGRAM='iTerm.app')
    check('WezTerm', 'iterm', TERM_PROGRAM='WezTerm')
    check('foot', 'sixel', TERM='foot')
    # Go TestWebShell: the web UI's shell draws Kitty graphics from inline bytes,
    # but a multiplexer inside it does not pass them through.
    check('web shell', 'kitty', TERM_PROGRAM='term-llm', COLORTERM='truecolor')
    check('web shell in Zellij', None, TERM_PROGRAM='term-llm', ZELLIJ='0')
    check('web shell in screen', None, TERM_PROGRAM='term-llm', STY='1.pts')
    check('unrecognized terminal', None, TERM_PROGRAM='unknown', COLORTERM='truecolor')
    check('forced none in iTerm2', None, TERM_PROGRAM='iTerm.app',
          TERM_LLM_IMAGE_PROTOCOL='none')
    print('OK: PTY image protocols and saved bytes')


if __name__ == '__main__':
    main()
