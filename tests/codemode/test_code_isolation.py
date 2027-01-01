#!/usr/bin/env python3
"""Guest imports have no ambient authority; inspect the real macOS worker policy."""

import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from chat_driver import Chat
from cell_fixture import CellTurns, cell_receipt


def assert_worker_sandbox(chat, canary):
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib')
    children = libproc.proc_listchildpids
    children.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    children.restype = ctypes.c_int
    sandbox_check = ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
    sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    sandbox_check.restype = ctypes.c_int
    path_filter = 1  # SANDBOX_FILTER_PATH
    controls = [(b'file-read-data', path_filter, os.fsencode(canary)),
                (b'file-write-data', path_filter, os.fsencode(canary)),
                (b'process-fork', 0), (b'network-outbound', 0),
                (b'network-inbound', 0), (b'mach-lookup', 0)]
    class FD(ctypes.Structure):
        _fields_ = [('number', ctypes.c_int32), ('kind', ctypes.c_uint32)]

    list_fds = libproc.proc_pidinfo
    list_fds.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    list_fds.restype = ctypes.c_int
    fds = (FD * 16)()
    pids = (ctypes.c_int * 32)()
    deadline = time.monotonic() + 3
    seen = {}
    while time.monotonic() < deadline:
        chat.read(.01)
        count = children(chat.pid, pids, ctypes.sizeof(pids))
        for pid in pids[:max(count, 0)]:
            seen[pid] = [sandbox_check(pid, *control) for control in controls]
            if seen[pid] == [1] * len(controls):  # -1 is a query error, not denial
                size = list_fds(pid, 1, 0, fds, ctypes.sizeof(fds))  # PROC_PIDLISTFDS
                assert size == ctypes.sizeof(FD), (pid, size)
                assert (fds[0].number, fds[0].kind) == (3, 2), (pid, fds[0].number, fds[0].kind)
                return
    raise AssertionError(('a real cell worker did not deny every ambient operation', seen))


def main():
    with tempfile.TemporaryDirectory() as root:
        canary = Path(root) / 'private.mjs'
        canary.write_text('export default "UNBRIDGED"\n')
        imports = json.dumps(['std', 'os', 'node:fs', 'node:child_process', canary.as_uri()])
        code = f"""
          for (const module of {imports}) {{
            let imported = false;
            try {{ await import(module); imported = true; }} catch {{}}
            if (imported) throw Error('ambient module available: ' + module);
          }}
          if ([globalThis.fetch, globalThis.process, globalThis.Deno].some(x => x !== undefined))
            throw Error('ambient host API');
          await sleep(950);
          return 'isolated';
        """
        turns = CellTurns([
            {'calls': [('spawn', 'spawn_script', {'code': code, 'max_wait': 0})]},
            {'calls': [('wait', 'wait_script', {"cell_from": "spawn", 'max_wait': 3})]},
            ['Isolation check finished'],
        ])
        with Chat(args=('--tools', 'spawn_script'), turns=turns, start=.02, gap=.01) as chat:
            turns.run = chat
            chat.send('Run the isolated cell\r')
            if sys.platform == 'darwin':
                assert_worker_sandbox(chat, canary)
            chat.expect('Isolation check finished', timeout=7)
            assert len(chat.requests) == 3, chat.requests
            begin = cell_receipt(chat.requests[1]['messages'][-1]['content'])
            end = cell_receipt(chat.requests[2]['messages'][-1]['content'])
            assert begin['status'] == 'running', begin
            assert end['cell_id'] == begin['cell_id'], (begin, end)
            assert end['status'] == 'completed' and end['output'].strip() == 'isolated', end
            assert chat.quit() == 0
    print('OK: live Code Mode worker denies ambient access and completes through its private bridge')


if __name__ == '__main__':
    main()
