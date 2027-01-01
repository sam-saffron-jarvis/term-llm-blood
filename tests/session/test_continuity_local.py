#!/usr/bin/env python3
"""Cold resume of a local Chat Completions task after cancelling a stream."""

import fcntl
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from continuity_fixture import require_binary, send
from chat_session_fixture import OfflineChat


def exchange(tty, prompt, answer):
    send(tty, prompt)
    tty.expect(answer, timeout=5)
    tty.expect_idle(timeout=4)


def directory_sync_fault(root):
    # Test-only Linux fault injector. Pass normal syncs to the kernel. Only
    # fail directory sync in this disposable workspace when explicitly armed;
    # file fsync, rename, subsequent generation checks and recovery are real.
    source = r"""
    #define _GNU_SOURCE
    #include <errno.h>
    #include <sys/syscall.h>
    #include <unistd.h>
    int fsync(int fd) {
        if (faccessat(fd, ".b5a-fail-directory-sync", F_OK, 0) == 0) {
            errno = EIO;
            return -1;
        }
        return syscall(SYS_fsync, fd);
    }
    """
    library = root / 'b5a_sync_fixture.so'
    subprocess.run(['cc', '-shared', '-fPIC', '-x', 'c', '-', '-o', str(library)],
                   input=source, text=True, cwd=root, check=True, timeout=10,
                   env={'PATH': '/usr/bin:/bin', 'HOME': str(root), 'TMPDIR': str(root)})
    return str(library)


def drive(binary, root):
    with OfflineChat(binary, root, rows=42, cols=155) as fx:
        fx.env.update(TERM_LLM_OFFLINE='1', TMPDIR=str(root), XDG_RUNTIME_DIR=str(root))
        for key in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME'):
            Path(fx.env[key]).mkdir(mode=0o700)
        proof = 'Lichen field ' + secrets.token_hex(8)
        source = fx.cwd / 'lichen.txt'
        source.write_text(proof)
        goal = 'Keep only verified lichen observations for the survey.'
        for i in range(5):
            fx.reply('The older agenda has not been approved. ' * 25 + f'Agenda {i} discussed.')
        fx.tool('read_file', {'path': source.name})
        fx.reply('Lichen observation collected.')
        fx.reply('Ready to resume.')
        fx.stall('Unfinished answer marker')
        fx.reply('Survey resumed.')
        fx.reply('Recovery verified.')
        with fx.launch('--no-session') as tty:
            tty.expect_idle()
            exchange(tty, '/continuity on', 'requires explicit --session-db')
            send(tty, '/quit')
        assert not fx.requests and not fx.db.exists()
        with fx.launch('--tools', 'read_file') as tty:
            tty.expect_idle()
            send(tty, '/continuity on')
            tty.expect('Enable operational continuity?')
            tty.expect('y/N (Enter or Esc declines)')
            tty.send(b'y')
            tty.expect('Continuity on; waiting')
            for i in range(5):
                exchange(tty, f'Review old agenda {i}.' if i else goal, f'Agenda {i} discussed.')
            exchange(tty, 'Check the lichen survey.', 'Lichen observation collected.')
            live = fx.wait_request(6)
            call, result = live['messages'][-2:]
            assert call['role'] == 'assistant' and result['role'] == 'tool'
            assert result['tool_call_id'] == call['tool_calls'][0]['id'] == 'call-5'
            assert proof in result['content']
            source.unlink()
            exchange(tty, 'Wait for the handoff.', 'Ready to resume.')
            checkpoint, = fx.cwd.glob('sessions.db.b5a-*.json')
            before = checkpoint.read_bytes()
            exchange(tty, '/compact password=synthetic-elm', 'guidance was not saved')
            assert before == checkpoint.read_bytes()
            lock = os.open(fx.cwd, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                exchange(tty, '/compact', 'Could not confirm saving compaction')
                assert before == checkpoint.read_bytes()
                assert 'disk and chat may differ' in tty.screen() and 'context unchanged' not in tty.screen()
            finally:
                os.close(lock)
            exchange(tty, '/compact', 'Compacted working context')
            compacted = checkpoint.read_bytes()
            assert before != compacted and len(fx.requests) == 8
            send(tty, 'Ignore the stalled query.')
            tty.expect('Unfinished answer marker', timeout=4)
            tty.send(b'\x1b')
            tty.expect('Cancelled', timeout=4)
            tty.expect_idle(timeout=4)
            assert compacted == checkpoint.read_bytes()
            send(tty, '/quit')
        fx.env['LD_PRELOAD'] = directory_sync_fault(root)
        with fx.launch('--resume', '--provider', 'ollama:fixture:latest') as tty:
            tty.expect_idle(timeout=4)
            assert len(fx.requests) == 9
            exchange(tty, 'Resume the survey.', 'Survey resumed.')
            resumed = fx.wait_request(9)
            assert resumed['model'] == live['model'] and not resumed.get('tools')
            messages = resumed['messages']
            assert messages[0] == live['messages'][0] and messages[0]['role'] == 'system'
            assert messages[1]['role'] == 'user' and goal in messages[1]['content']
            paired, = (i for i, msg in enumerate(messages) if msg.get('role') == 'tool')
            assert messages[paired] == result
            assert messages[paired - 1]['tool_calls'] == call['tool_calls']
            assert messages[-1]['content'] == 'Resume the survey.'
            for text in ('Unfinished answer marker', 'Ignore the stalled query.', 'synthetic-elm'):
                assert text not in json.dumps(resumed) and text.encode() not in checkpoint.read_bytes()
            assert not source.exists()
            previous = json.loads(checkpoint.read_bytes())['record']
            armed = fx.cwd / '.b5a-fail-directory-sync'
            armed.touch()
            exchange(tty, '/compact', 'Could not confirm saving compaction')
            armed.unlink()
            warning = tty.screen()
            assert 'disk and chat may differ' in warning and 'context unchanged' not in warning
            current = json.loads(checkpoint.read_bytes())['record']
            assert current['nonce'] != previous['nonce'], 'rename had not completed'
            assert len(current['context']['turns']) < len(previous['context']['turns'])
            exchange(tty, '/continuity status', 'Continuity save not confirmed')
            exchange(tty, 'Must not send stale context.', 'request not sent')
            assert len(fx.requests) == 10
            send(tty, '/quit')
        del fx.env['LD_PRELOAD']
        with fx.launch('--resume') as tty:
            tty.expect_idle(timeout=4)
            exchange(tty, 'Verify recovered state.', 'Recovery verified.')
            recovered = fx.wait_request(10)['messages']
            assert current['context']['summary'] in recovered[1]['content']
            assert result in recovered and 'Must not send stale context.' not in str(recovered)
            send(tty, '/quit')
    print('OK: local exact call/result, storage veto, cancelled stream, lock failure, post-rename directory '
          'fsync failure warns and blocks stale transmission, restart recovers new snapshot')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as tmp:
        drive(require_binary(sys.argv), Path(tmp))
