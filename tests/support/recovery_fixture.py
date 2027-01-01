"""Disposable native chat PTYs and real-process crash helpers for recovery tests."""

from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import signal
import struct
import time

from readers_fixture import Transcript
from continuity_fixture import (ContinuityFixture, PROFILE, calls, enable_profile, last_user, replay,
                         require_binary, send, tool_names, wire_route)
from chat_session_fixture import Terminal


class RecoveryFixture(ContinuityFixture):
    """Use the inherited isolated home, profile, and synthetic Responses peer."""

    @contextmanager
    def launch(self, *flags, agent=PROFILE, rows=44, cols=166):
        argv = [self.binary, 'chat', '--session-db', str(self.db), *map(str, flags)]
        if agent is not None:
            argv.append('@' + agent)
        tty = Terminal(self.binary, argv, self.env, self.cwd, rows, cols)
        tty.frame = Transcript(rows, cols)
        try:
            yield tty
            if tty.code != -signal.SIGKILL:
                tty.finish()
        except AssertionError as exc:
            with self._changed:
                errors = tuple(self._errors)
            if errors:
                raise AssertionError(('loopback peer rejected traffic', errors)) from exc
            raise
        finally:
            tty.close()

    def session_detail(self, selector='#1'):
        proc = self.run('sessions', 'show', '--json', '--session-db', self.db, selector, timeout=5)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        return json.loads(proc.stdout)


def hard_kill(tty, timeout=4):
    """SIGKILL the PTY process group and verify actual signal death, no exit hook."""
    assert tty.code is None, tty.code
    os.killpg(tty.pid, signal.SIGKILL)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid, status = os.waitpid(tty.pid, os.WNOHANG)
        if pid:
            tty.code = os.waitstatus_to_exitcode(status)
            break
        tty.read(.01)
    assert tty.code == -signal.SIGKILL, (tty.code, tty.screen())


def confirm_continuity(tty, fixture):
    """Exercise direct local opt-in without assuming when a zero-turn row exists."""
    tty.expect_idle(timeout=5)
    posts = fixture.posts
    send(tty, '/continuity on')
    tty.expect('Enable operational continuity?', timeout=5)
    tty.expect('y/N (Enter or Esc declines)', timeout=3)
    disclosure = tty.screen()
    for text in ('private local companion', 'selected provider', 'No tools or grants are replayed'):
        assert text in disclosure, disclosure
    assert fixture.posts == posts
    tty.send(b'y')
    tty.expect('Continuity on;', timeout=5)
    tty.expect_idle(timeout=5)
    assert fixture.posts == posts


@contextmanager
def watch_effect(path, *, opens=False):
    """Drain target replacement/write events and, optionally, open attempts."""
    event = struct.Struct('iIII')
    close_write, opened, moved_to, overflow = 0x08, 0x20, 0x80, 0x4000
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'inotify_init1')
    try:
        path = Path(path)
        mask = close_write | moved_to | (opened if opens else 0)
        if libc.inotify_add_watch(fd, os.fsencode(path.parent), mask) < 0:
            raise OSError(ctypes.get_errno(), 'inotify_add_watch')

        def drain():
            hits = []
            while True:
                try:
                    packet = os.read(fd, 65536)
                except BlockingIOError:
                    return hits
                at = 0
                while at < len(packet):
                    _, mask, _, size = event.unpack_from(packet, at)
                    at += event.size
                    name = os.fsdecode(packet[at:at + size].split(b'\0', 1)[0])
                    at += size
                    assert not mask & overflow, 'effect watch overflowed'
                    if name == path.name:
                        hits.append(mask)

        yield drain
    finally:
        os.close(fd)
