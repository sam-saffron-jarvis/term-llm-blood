#!/usr/bin/env python3
"""Blood-only coverage for preview when any review descriptor is non-TTY."""
import errno
import fcntl
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import termios

from multi_file_edit_fixture import Fixture


FILES = {'a.txt': b'alpha\n', 'b.txt': b'beta\n'}
ARGS = ('--diff-format=replace', '-f', 'a.txt', '-f', 'b.txt', 'uppercase both')
REPLY = ''.join(
    f'[FILE: {name}]\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n[/FILE]\n'
    for name, old, new in (('a.txt', 'alpha', 'ALPHA'), ('b.txt', 'beta', 'BETA'))
)
PATCH = (b'--- a.txt\n+++ a.txt\n@@ -1 +1 @@\n-alpha\n+ALPHA\n'
         b'--- b.txt\n+++ b.txt\n@@ -1 +1 @@\n-beta\n+BETA\n')


def state(root):
    targets = []
    for name in FILES:
        path = root / name
        st = path.stat()
        targets.append((path.read_bytes(), st.st_dev, st.st_ino, st.st_mode,
                        st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    # A temp file created and removed in the target directory still changes
    # its timestamps. Preview must not even prepare a filesystem replacement.
    directory = root.stat()
    return targets, sorted(p.name for p in root.iterdir()), directory.st_mtime_ns, directory.st_ctime_ns


def assert_preview(label, fx, before, code, stdout, stderr):
    assert code == 0, (label, code, stdout, stderr)
    assert PATCH in stdout.replace(b'\r\n', b'\n'), (label, stdout)
    assert b'Apply?' not in stdout + stderr, (label, stdout, stderr)
    assert len(fx.requests) == 1, (label, len(fx.requests))
    assert state(fx.root) == before, (label, 'preview changed a target or its directory')


def check_captured(exe):
    with Fixture(exe, FILES, REPLY) as fx:
        before = state(fx.root)
        cp = fx.run(*ARGS, input=b'y\n')
        assert_preview('captured stdout + piped y', fx, before, cp.returncode, cp.stdout, cp.stderr)


def read_pty(master):
    os.set_blocking(master, False)
    chunks = []
    while True:
        try:
            chunk = os.read(master, 4096)
        except BlockingIOError:
            break
        except OSError as exc:
            if exc.errno != errno.EIO:  # Linux PTY hangup after the slave closes.
                raise
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b''.join(chunks)


def run_redirected(fx, redirected, file):
    master, slave = os.openpty()
    try:
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 60, 100, 0, 0))
            streams = {name: slave for name in ('stdin', 'stdout', 'stderr')}
            options = {}
            if redirected == 'stdin':
                del streams['stdin']
                options['input'] = b'y\n'  # subprocess supplies the sole non-TTY descriptor.
            else:
                streams[redirected] = file
                # A canonical line is available on the terminal, too. Correct
                # preview never consumes it as a review decision.
                os.write(master, b'y\n')
            cp = subprocess.run(fx.argv(*ARGS), cwd=fx.root, env={**fx.env, 'TERM': 'xterm'},
                                start_new_session=True, timeout=10, **streams, **options)
        finally:
            os.close(slave)
        terminal = read_pty(master)
    finally:
        os.close(master)
    file.seek(0)
    redirected_output = file.read()
    if redirected == 'stdout':
        return cp.returncode, redirected_output, terminal
    return cp.returncode, terminal, redirected_output


def check_redirected(exe):
    for redirected in ('stdin', 'stdout', 'stderr'):
        with Fixture(exe, FILES, REPLY) as fx, tempfile.TemporaryFile(dir=fx.root.parent) as file:
            before = state(fx.root)
            code, stdout, stderr = run_redirected(fx, redirected, file)
            assert_preview(f'only {redirected} redirected', fx, before, code, stdout, stderr)


def check_pty_dry_run(exe):
    with Fixture(exe, FILES, REPLY) as fx:
        before = state(fx.root)
        with fx.pty(*ARGS, '--dry-run') as cli:
            # Do not send any response: explicit preview must exit by itself.
            code, output = cli.finish()
        assert_preview('PTY dry-run', fx, before, code, output, b'')


if __name__ == '__main__':
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_captured(exe)
    check_redirected(exe)
    check_pty_dry_run(exe)
