#!/usr/bin/env python3
"""Disabled built-ins: python3 -B tests/agents/test_builtin_disabled.py /path/to/term-llm."""

from contextlib import closing
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from chat_driver import _turn_packets
from chat_session_fixture import Terminal
from test_ask import mock_openai_server


PROMPT = 'Read the synthetic profile check.'
SYSTEM = 'Synthetic developer manifest marker.'
REPLY = 'Local fixture reply.'
# Use an explicit, working loopback route even if the built-in has defaults.
ARGS = ('-p', 'ollama:fixture', '@developer', PROMPT)
TIMEOUT = 5


def chat_exit(tty):
    # This preflight must exit on its own; don't send a quit command.
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        pid, status = os.waitpid(tty.pid, os.WNOHANG)
        if pid:
            tty.code = os.waitstatus_to_exitcode(status)
            return tty.code, tty.screen()
        tty.read(min(.02, max(0, deadline - time.monotonic())))
    raise AssertionError(('disabled developer chat did not exit', tty.screen()))


def expect_unavailable(code, output):
    text = ' '.join(output.casefold().split())
    assert code > 0, (code, output)
    assert re.search(r'\bagents?\b', text), output
    assert re.search(r'\b(?:not found|disabled|unknown|unavailable)\b', text), output


def check(binary):
    packets = b''.join(_turn_packets([REPLY]))

    def respond(_index, request):
        if (request.method, request.path) != ('POST', '/v1/chat/completions'):
            return 404, {'error': 'unexpected fixture endpoint'}
        return 200, packets, {'Content-Type': 'text/event-stream'}

    with tempfile.TemporaryDirectory(prefix='blood-a09-disabled-') as tmp, \
            mock_openai_server(respond) as server:
        root = Path(tmp).resolve()
        home = root / 'home'
        xdg = root / 'config'
        config = xdg / 'term-llm'
        config.mkdir(parents=True)
        home.mkdir()
        (config / 'config.yaml').write_text(
            'default_provider: ollama\n'
            'providers:\n  ollama:\n    type: openai_compatible\n    model: fixture\n'
            f'    base_url: {server.base_url}\n'
            'agents:\n  use_builtin: false\n'
            'sessions:\n  enabled: false\n', encoding='utf-8')
        env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', NO_COLOR='1',
                   LC_ALL='C.UTF-8', HOME=str(home), XDG_CONFIG_HOME=str(xdg),
                   XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
                   XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root),
                   TERM_LLM_SKIP_UPDATE_CHECK='1')

        def ask():
            return subprocess.run([str(binary), 'ask', *ARGS], cwd=root, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  encoding='utf-8', timeout=TIMEOUT, check=False)

        def chat():
            return closing(Terminal(binary, [str(binary), 'chat', *ARGS], env, root, 24, 120))

        failed_ask = ask()
        expect_unavailable(failed_ask.returncode, failed_ask.stderr + failed_ask.stdout)
        assert not server.requests, 'disabled developer ask contacted the provider'

        with chat() as tty:
            expect_unavailable(*chat_exit(tty))
        assert not server.requests, 'disabled developer chat contacted the provider'

        # Change only the local profile bundle; keep agents.use_builtin false.
        profile = config / 'agents' / 'developer'
        profile.mkdir(parents=True)
        (profile / 'agent.yaml').write_text('name: Local developer\n', encoding='utf-8')
        (profile / 'system.md').write_text(SYSTEM + '\n', encoding='utf-8')

        user_ask = ask()
        assert user_ask.returncode == 0 and REPLY in user_ask.stdout, user_ask
        assert len(server.requests) == 1, len(server.requests)
        with chat() as tty:
            tty.expect(REPLY, timeout=TIMEOUT)
            tty.send(b'/quit\r')
            tty.finish(timeout=TIMEOUT)
        assert len(server.requests) == 2, len(server.requests)
        assert not server.errors, server.errors
        for request in server.requests:
            assert (request.method, request.path) == ('POST', '/v1/chat/completions')
            assert isinstance(request.json_body, dict), request.raw_body
            messages = request.json_body['messages']
            for role, marker in (('system', SYSTEM), ('user', PROMPT)):
                assert any(message.get('role') == role and marker in message.get('content', '')
                           for message in messages), messages


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: disabled developer ask/chat stay offline; a local developer still works')
