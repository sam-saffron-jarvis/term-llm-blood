#!/usr/bin/env python3
"""Check the real worker boundary, heap limit, and crash cleanup."""

import ctypes
import os
from pathlib import Path
import signal
import sys
import time

from chat_driver import Chat


def proc_status(pid):
    return dict(line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines())


def linux_worker(chat):
    parent_filters = int(proc_status(chat.pid)['Seccomp_filters'])
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        chat.read(.01)
        for path in Path(f'/proc/{chat.pid}/task').glob('*/children'):
            try:
                children = path.read_text().split()
            except FileNotFoundError:
                continue
            for pid in map(int, children):
                try:
                    status = proc_status(pid)
                    if int(status['Seccomp_filters']) <= parent_filters:
                        continue
                    assert int(status['Seccomp']) == 2 and int(status['NoNewPrivs']) == 1, status
                    argv = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
                    # The worker execs with only argv[0]; it must not inherit
                    # the address space and command line of the chat process.
                    assert argv == [b'/proc/self/exe', b''], argv
                    return pid
                except FileNotFoundError:
                    continue
    raise AssertionError(('no filtered Code Mode worker', chat.text[-1000:]))


def darwin_worker(chat):
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib')
    children = libproc.proc_listchildpids
    children.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    children.restype = ctypes.c_int
    sandbox = ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
    sandbox.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    sandbox.restype = ctypes.c_int
    pids = (ctypes.c_int * 32)()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        chat.read(.01)
        count = children(chat.pid, pids, ctypes.sizeof(pids))
        for pid in pids[:max(count, 0)]:
            if sandbox(pid, b'process-fork', 0) == 1:
                return pid
    raise AssertionError(('no sandboxed Code Mode worker', chat.text[-1000:]))


def assert_cleanup():
    turns = [{'calls': [('spawn', 'spawn_script', {
        'code': 'await sleep(900); await sleep(900); return 42', 'max_wait': 0,
    })]}, ['Spawned worker']]
    with Chat(args=('--tools', 'spawn_script'), turns=turns, start=.01, gap=0) as chat:
        chat.send('Run a cell and leave it running\r')
        pid = linux_worker(chat) if sys.platform == 'linux' else darwin_worker(chat)
        # Kill only the host, not the entire process group. The worker's
        # independent parent-death guard must stop it before its sleeps finish.
        os.kill(chat.pid, signal.SIGKILL)
        assert chat.finish() == -signal.SIGKILL
        deadline = time.monotonic() + .75
        while time.monotonic() < deadline:
            try:
                if sys.platform == 'linux':
                    if proc_status(pid)['State'].lstrip().startswith('Z'):
                        return  # stopped; the container init may reap it later
                else:
                    os.kill(pid, 0)
            except (FileNotFoundError, ProcessLookupError):
                return
            time.sleep(.01)
        raise AssertionError(f'Code Mode worker {pid} survived host death')


with Chat() as chat:
    chat.send('/code return new ArrayBuffer(64 * 1024 * 1024).byteLength\r')
    chat.expect('Error', timeout=5)
    assert not chat.requests, chat.requests
    chat.send("/code return ['heap', 'held'].join(' limit ')\r")
    chat.expect('heap limit held')
    assert chat.quit() == 0

if sys.platform in ('darwin', 'linux'):
    assert_cleanup()
