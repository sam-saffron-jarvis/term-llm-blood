#!/usr/bin/env python3
"""Web agent launch must resolve symlinks when checking private storage disjointness."""

from pathlib import Path
import socket
import subprocess
import sys

from web_agent_fixture import Fixture
from test_web_agent_controls import json_request
from test_web_default_and_session_agents import launch_unpinned, stop_proc


def expect_launch_rejected(cmd, cwd, env, label):
    proc = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=15)
    assert proc.returncode != 0, (label, 'expected startup failure', proc.stdout, proc.stderr)
    combined = proc.stdout + proc.stderr
    assert 'disjoint from private web storage' in combined, (label, combined)


def main():
    binary = Path(sys.argv[1]).resolve()

    with Fixture(enabled=('read_file',)) as fx:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]

        # Symlinked XDG_DATA_HOME pointing directly at the workspace.
        xdg_link = fx.root / 'xdg-alias'
        xdg_link.symlink_to(fx.workspace)
        env = dict(fx.env, XDG_DATA_HOME=str(xdg_link))

        # 1. With --read-dir
        expect_launch_rejected([
            str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
            '--base-path', '/chat', '--no-search', '--auth', 'bearer', '--token', fx.token,
            '--agent', fx.agent, '--approval', 'prompt', '--read-dir', str(fx.workspace),
        ], fx.workspace, env, 'symlink-with-read-dir')
        assert not (fx.workspace / 'term-llm').exists()
        assert not (fx.workspace / 'term-llm-blood').exists()

        # 2. Without --read-dir (check must run on every agent launch, not only --read-dir)
        expect_launch_rejected([
            str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
            '--base-path', '/chat', '--no-search', '--auth', 'bearer', '--token', fx.token,
            '--agent', fx.agent, '--approval', 'prompt',
        ], fx.workspace, env, 'symlink-without-read-dir')
        assert not (fx.workspace / 'term-llm').exists()
        assert not (fx.workspace / 'term-llm-blood').exists()

        # 3. Direct non-symlinked XDG_DATA_HOME == workspace without --read-dir
        env_direct = dict(fx.env, XDG_DATA_HOME=str(fx.workspace))
        expect_launch_rejected([
            str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
            '--base-path', '/chat', '--no-search', '--auth', 'bearer', '--token', fx.token,
            '--agent', fx.agent, '--approval', 'prompt',
        ], fx.workspace, env_direct, 'direct-without-read-dir')

        # 4. Dangling symlink at XDG_DATA_HOME/term-llm must also fail closed
        dangling_base = fx.root / 'dangling-data'
        dangling_base.mkdir()
        (dangling_base / 'term-llm').symlink_to(fx.workspace / 'future-target')
        env_dangling = dict(fx.env, XDG_DATA_HOME=str(dangling_base))
        expect_launch_rejected([
            str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
            '--base-path', '/chat', '--no-search', '--auth', 'bearer', '--token', fx.token,
            '--agent', fx.agent, '--approval', 'prompt',
        ], fx.workspace, env_dangling, 'dangling-symlink')

        # 5. Unpinned server (in-memory sessions) launching a per-session agent
        # with symlinked XDG_DATA_HOME must also refuse the agent launch.
        fx.config.write_text(fx.config.read_text(encoding='utf-8') + '\nsessions:\n  enabled: false\n', encoding='utf-8')
        saved_env = fx.env
        fx.env = env
        proc, log_file, server = launch_unpinned(fx, binary, ['--yolo'], auth=True)
        try:
            body = json_request(server, 'POST', '/v1/responses', payload={
                'input': [{'role': 'user', 'content': 'hello'}],
                'stream': True,
                'agent': fx.agent,
            }, status=500, token=fx.token)
            assert 'disjoint from private web storage' in str(body), body
        finally:
            fx.env = saved_env
            stop_proc(proc, log_file)

    print('web scope symlink check ok')


if __name__ == '__main__':
    main()
