#!/usr/bin/env python3
"""Candidate only: python3 -B tests/chat/test_paste_limits_hangup.py /absolute/blood-term."""

import errno
import fcntl
import os
from pathlib import Path
import pty
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
from contextlib import contextmanager


@contextmanager
def terminal():
    master, slave = pty.openpty()
    fds = [master, slave]

    def close(fd):
        fds.remove(fd)
        os.close(fd)

    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
        yield master, slave, close
    finally:
        for fd in fds:
            os.close(fd)


class Trace:
    def __init__(self, output, peer):
        self.output = output
        self.peer = peer
        self.raw = bytearray()

    def pump(self, delay):
        reads = [self.peer] if self.output is None else [self.peer, self.output]
        ready, _, _ = select.select(reads, [], [], delay)
        # This command must not dial the provider, let alone POST. Leave every
        # connection unaccepted so a dial remains observable after child exit.
        assert self.peer not in ready, 'unexpected loopback provider connection'
        if self.output is not None and self.output in ready:
            try:
                data = os.read(self.output, 8192)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            self.raw.extend(data)
            assert len(self.raw) <= 65536, 'unexpectedly large chat output'
            if not data:
                self.output = None

    def until(self, predicate, failure, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate():
            remaining = deadline - time.monotonic()
            assert remaining > 0, (failure, bytes(self.raw[-240:]))
            self.pump(min(.025, remaining))


def run(binary, root, peer):
    dirs = {key: root / name for key, name in {
        'HOME': 'home', 'XDG_CONFIG_HOME': 'config', 'XDG_CACHE_HOME': 'cache',
        'XDG_DATA_HOME': 'data', 'XDG_STATE_HOME': 'state',
        'XDG_RUNTIME_DIR': 'runtime', 'TMPDIR': 'tmp',
    }.items()}
    for directory in dirs.values():
        directory.mkdir(mode=0o700)
    work = root / 'work'
    work.mkdir()
    config = dirs['XDG_CONFIG_HOME'] / 'term-llm'
    config.mkdir()
    (config / 'config.yaml').write_text(
        'default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
        f'    model: fixture\n    base_url: http://127.0.0.1:{peer.getsockname()[1]}/v1\n',
        encoding='utf-8',
    )
    env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', LC_ALL='C.UTF-8',
               TERM_LLM_SKIP_UPDATE_CHECK='1', **{k: str(v) for k, v in dirs.items()})
    args = [binary, 'chat', '--no-session', '--provider', 'ollama:fixture',
            '--tools', 'none', '--approval', 'prompt']
    with terminal() as (input_fd, input_slave, close_input), \
            terminal() as (output_fd, output_slave, close_output):
        # Neither slave is controlling: closing stdin's last master produces
        # real input loss, without a kernel SIGHUP short-circuiting the reader.
        # Output stays usable to observe the product's own cleanup sequence.
        child = subprocess.Popen(args, cwd=work, env=env, stdin=input_slave,
                                 stdout=output_slave, stderr=output_slave,
                                 start_new_session=True, close_fds=True)
        try:
            close_input(input_slave)
            close_output(output_slave)
            trace = Trace(output_fd, peer)
            trace.until(lambda: b'\x1b[?2004h' in trace.raw and b'\x1b[?25h' in trace.raw,
                        'no initial composer paint')
            flags = termios.tcgetattr(input_fd)[3]
            assert not flags & (termios.ICANON | termios.ECHO), 'chat was not in raw input mode'
            prefix = b'UNSENT_DRAFT'
            written = os.write(input_fd, prefix)
            assert written == len(prefix), 'short write of draft prefix'
            trace.until(lambda: prefix in trace.raw, 'draft prefix was not painted')

            # Enter-like bytes must remain quarantined, including when ending
            # with a partial closing delimiter and no further input.
            fragment = b'\x1b[200~UNFINISHED_FRAME\rsecond line\n\x1b[20'
            written = os.write(input_fd, fragment)
            assert written == len(fragment), 'short write of unfinished frame'
            pause_end = time.monotonic() + 1.25
            while (remaining := pause_end - time.monotonic()) > 0:
                assert child.poll() is None, ('quit before input hangup', child.returncode)
                trace.pump(min(.025, remaining))
            assert b'UNFINISHED_FRAME' not in trace.raw, 'unfinished frame escaped into the UI'
            assert child.poll() is None, ('quit before input hangup', child.returncode)
            close_input(input_fd)

            trace.until(lambda: child.poll() is not None,
                        'child did not exit after stdin PTY hangup')
            trace.until(lambda: trace.output is None, 'terminal output did not close')
            trace.pump(0)  # Check the listener again after normal wait/reap.
            assert child.returncode == 1, ('expected terminal error exit', child.returncode)
            assert b'\x1b[?2004l' in trace.raw and b'\x1b[?1049l' in trace.raw, (
                'child exited without restoring display modes', bytes(trace.raw[-240:]))
            assert b'UNFINISHED_FRAME' not in trace.raw, 'unfinished frame escaped during exit'
        finally:
            if child.poll() is None:
                child.kill()  # Failure cleanup only, never evidence of hangup handling.
                child.wait(timeout=2)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_paste_limits_hangup.py /absolute/blood-term')
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='a37-hangup-') as tmp, \
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
        peer.bind(('127.0.0.1', 0))
        peer.listen()
        run(binary, Path(tmp), peer)
    print('OK: stdin PTY hangup ended chat without submitting its unfinished paste')


if __name__ == '__main__':
    main()
