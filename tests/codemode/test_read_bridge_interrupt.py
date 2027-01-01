#!/usr/bin/env python3
"""A real SIGINT during a live Code Mode read cell stops the turn."""

import ctypes
import os
import select
import signal
import sys

from chat_driver import Chat


CODE = '''
const first = await tools.read_file({path:"first.txt"});
if (first.isError) throw Error("first fixture did not open");
store("unfinished", first.text);
await sleep(950);
await sleep(750);
const late = await tools.read_file({path:"late.txt"});
return late.text;
'''


def check():
    # Observe only opens of the two synthetic fixtures. The first open is a
    # barrier proving the parent broker really started servicing this cell.
    libc = ctypes.CDLL(None, use_errno=True)
    in_open = 0x20
    with Chat(args=('--tools', 'spawn_script,read_file'), gap=0, start=.02,
              turns=[{'calls': [('interrupt', 'spawn_script', {'code': CODE})]}]) as s:
        paths = [s.root / name for name in ('first.txt', 'late.txt')]
        first_marker, late_marker = 'FIRST-FIXTURE-7319', 'LATE-FIXTURE-8371'
        paths[0].write_text(first_marker, encoding='utf-8')
        paths[1].write_text(late_marker, encoding='utf-8')
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        assert fd >= 0, os.strerror(ctypes.get_errno())
        try:
            for path in paths:
                assert libc.inotify_add_watch(fd, os.fsencode(path), in_open) >= 0, path
            s.send('Run the interruption control\r')
            assert select.select([fd], [], [], 5)[0], s.text[-900:]
            # a single IN_OPEN notification (regular file, no name payload)
            assert len(os.read(fd, 4096)) == 16
            os.kill(s.pid, signal.SIGINT)
            # Pinned Go internal/app/chat/once.go returns exitcode.Cancel()
            # for a context-cancelled Bubble Tea kill; exitcode.Cancelled is 130.
            assert s.finish(timeout=1.4) == 130, s.text[-900:]
            assert not select.select([fd], [], [], 0)[0], 'late fixture was opened'
            assert len(s.requests) == 1, s.requests
            assert b'\x1b[?1049l' in s.raw, 'alternate screen not restored'
            assert first_marker not in s.text and late_marker not in s.text
        finally:
            os.close(fd)


if __name__ == '__main__':
    if sys.platform != 'linux':
        print('SKIP: this test requires Linux inotify')
        sys.exit(0)
    check()
    print('OK: SIGINT during live bridge suppresses later reads and model replay, and restores the terminal')
