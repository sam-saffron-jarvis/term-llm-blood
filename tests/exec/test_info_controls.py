#!/usr/bin/env python3
"""Streamed command help must strip display controls and remain advisory."""

from info_viewer_driver import Info, ITEMS


STRIPPED = '\x00\x08\r\x7f\x85\u200b\u2028\u202e'
CSI = '\x1b[?9876h'
OSC = '\x1b]7777;info-control-probe\x07'


def main():
    selected_marker = 'info-selected-ran'
    help_marker = 'info-help-ran'
    items = [dict(item) for item in ITEMS]
    items[0]['command'] = f': > {selected_marker}'
    parts = [
        f'Before{STRIPPED}After\n\n{CSI}{OSC}\n\n',
        f'Later help text.\n\n```sh\n: > {help_marker}\n```\n',
    ]
    with Info(parts=parts, items=items, split=19) as s:
        s.open()
        s.expect('BeforeAfter')
        s.expect('Later help text.')
        s.expect(help_marker)
        s.leave()
        s.send('q')
        assert s.finish() == 0
        assert len(s.requests) == 2, 'expected selector and help requests only'
        assert not s.stdout, 'help or selected command wrote to stdout'
        for marker in (selected_marker, help_marker):
            assert not (s.root / marker).exists(), f'{marker}: command ran'

        # The fixture's text view strips ANSI/CR, so check the bytes the terminal
        # actually received. Match our unique escapes, not legitimate UI ANSI.
        for unsafe in (CSI, OSC[:-1], '\x07', *STRIPPED.replace('\r', '')):
            assert unsafe.encode() not in s.raw, f'unsafe help control: {unsafe!r}'
        assert b'Before\rAfter' not in s.raw, 'help emitted a carriage return'


if __name__ == '__main__':
    main()
    print('OK: streamed command help strips controls without executing commands')
