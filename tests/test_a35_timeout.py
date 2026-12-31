#!/usr/bin/env python3
"""A standalone ACP prompt deadline stops the companion and its child."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

PEER = '''#!/usr/bin/python3 -I
import json
import os
from pathlib import Path
import signal
import sys

root = Path(__file__).resolve().parent
model = 'gemini-4-neon-high'
if sys.argv[1:] == ['--version']:
    print('agy 1.5.25')
    sys.exit(0)
if sys.argv[1:4] == ['conversations', 'clean', '-y']:
    sys.exit(0)
assert sys.argv[1] == 'acp'
with (root / 'launches').open('a') as log:
    log.write('acp\\n')


def identity(pid):
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return pid, int(fields[19])  # starttime, to distinguish recycled PIDs


selected = False
for line in sys.stdin:
    msg = json.loads(line)
    assert msg['jsonrpc'] == '2.0'
    method = msg['method']
    if method == 'initialize':
        assert msg['params']['protocolVersion'] == 1
        reply = dict(protocolVersion=1, agentCapabilities=dict(
            loadSession=True, promptCapabilities=dict(image=True),
            sessionCapabilities=dict(resume={}, close={}),
            _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
    elif method == 'session/new':
        reply = dict(sessionId='stall', configOptions=[dict(id='model', type='select',
                     currentValue='other', options=[dict(value=model)])])
    elif method == 'session/set_config_option':
        assert msg['params'] == dict(sessionId='stall', configId='model', value=model)
        selected = True
        reply = dict(configOptions=[dict(id='model', type='select', currentValue=model,
                                        options=[dict(value=model)])])
    elif method == 'session/prompt':
        assert selected and msg['params']['sessionId'] == 'stall'
        # Neither process reads more ACP or exits on EOF. The child also ignores
        # TERM so merely stopping/reaping the parent is insufficient.
        read_fd, write_fd = os.pipe()
        child = os.fork()
        signal.alarm(12)  # backstop if the test harness itself is interrupted
        if child == 0:
            os.close(read_fd)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            os.write(write_fd, b'+')
            os.close(write_fd)
        else:
            os.close(write_fd)
            assert os.read(read_fd, 1) == b'+'
            os.close(read_fd)
            ready = root / 'ready'
            staging = ready.with_suffix('.tmp')
            staging.write_text(json.dumps([identity(os.getpid()), identity(child)]))
            staging.rename(ready)
        while True:
            signal.pause()
    else:
        raise AssertionError('unexpected RPC method')
    print(json.dumps(dict(jsonrpc='2.0', id=msg['id'], result=reply)), flush=True)
'''


def live(pid, start):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return False
    # An orphan zombie cannot execute and may outlast the test under container PID 1.
    return int(fields[19]) == start and fields[0] not in ('Z', 'X')


def check(source):
    with tempfile.TemporaryDirectory(prefix='a35-timeout-') as temp:
        root = Path(temp)
        env = dict(TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8',
                   TERM_LLM_SKIP_UPDATE_CHECK='1')
        for key, directory in (
            ('HOME', 'home'), ('PATH', 'bin'), ('TMPDIR', 'tmp'),
            ('XDG_CONFIG_HOME', 'config'), ('XDG_CACHE_HOME', 'cache'),
            ('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
            ('XDG_RUNTIME_DIR', 'runtime'),
        ):
            path = root / directory
            path.mkdir(mode=0o700)
            env[key] = str(path)
        bindir = Path(env['PATH'])
        binary = bindir / 'term-llm'
        shutil.copy2(source, binary)
        peer = bindir / 'agy'
        peer.write_text(PEER, encoding='utf-8')
        peer.chmod(0o700)
        config = root / 'config.yaml'
        config.write_text('default_provider: agy-bin\nproviders:\n'
                          '  agy-bin: {model: gemini-4-neon-high}\n', encoding='utf-8')
        env['TERM_LLM_CONFIG'] = str(config)
        ready = bindir / 'ready'
        processes = []
        try:
            started = time.monotonic()
            result = subprocess.run(
                [str(binary), 'ask', '--text', '--no-spinner', '--tools', 'none',
                 '--timeout=3s', 'Fixture prompt'],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=9,
            )
            elapsed = time.monotonic() - started
            assert ready.is_file(), 'ACP peer did not reach its stalled prompt with a child'
            processes = json.loads(ready.read_text())
            assert (bindir / 'launches').read_text().splitlines() == ['acp'], 'ACP retried'
            assert elapsed >= 2.8, 'CLI returned before the requested provider deadline'
            assert result.returncode > 0, 'expected a normal CLI error exit'
            assert not result.stdout.strip(), 'stalled ACP turn published output'
            assert any(word in result.stderr.lower() for word in
                       (b'timeout', b'timed out', b'deadline')), 'missing timeout diagnostic'
            # Allow the killed child to be scheduled once before checking /proc.
            end = time.monotonic() + 0.5
            while any(live(*proc) for proc in processes) and time.monotonic() < end:
                time.sleep(0.01)
            assert not live(*processes[0]), 'stalled ACP companion survived the deadline'
            assert not live(*processes[1]), 'stalled ACP companion child survived the deadline'
        finally:
            # A regression must not leave synthetic children running after a failure.
            if not processes and ready.is_file():
                processes = json.loads(ready.read_text())
            for pid, start in reversed(processes):
                if live(pid, start):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: standalone ACP prompt deadline stops the companion and child')
