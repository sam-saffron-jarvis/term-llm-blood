#!/usr/bin/env python3
"""Built-in route policy: python3 -B tests/agents/test_builtin_limits.py /path/to/term-llm."""

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from chat_session_fixture import Terminal
from test_ask import mock_openai_server


LITERAL = 'ollama:qwen3.5:9b'
WILDCARD_ROUTE = 'ollama:alternate-fixture:tag'
UNSUPPORTED = 'cursor-bin:gemini-4-neon-high'
FALLBACK_MODEL = 'fixture:latest'
TIMEOUT = 3


def check(binary):
    def unexpected_request(_index, _request):
        return 500, {'error': 'preflight must not contact the provider'}, None

    with tempfile.TemporaryDirectory(prefix='blood-a09-limits-') as tmp, \
            mock_openai_server(unexpected_request) as server:
        root = Path(tmp).resolve()
        home = root / 'home'
        home.mkdir()
        xdg = root / 'config'
        config_dir = xdg / 'term-llm'
        config_dir.mkdir(parents=True)
        config = config_dir / 'config.yaml'
        env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', NO_COLOR='1',
                   LC_ALL='C.UTF-8', HOME=str(home), XDG_CONFIG_HOME=str(xdg),
                   XDG_DATA_HOME=str(root / 'data'), XDG_STATE_HOME=str(root / 'state'),
                   XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root),
                   TERM_LLM_SKIP_UPDATE_CHECK='1')

        def preferences(*allowed_models):
            config.write_text(
                'default_provider: ollama\n'
                'providers:\n  ollama:\n    type: openai_compatible\n'
                f'    model: {FALLBACK_MODEL}\n    base_url: {server.base_url}\n'
                f'proxy:\n  url: {server.base_url.removesuffix("/v1")}\n'
                '  token: fake-test-only\n  providers: [chatgpt]\n'
                'sessions:\n  enabled: false\n'
                'agents:\n  preferences:\n    developer:\n'
                '      provider: cursor-bin\n      model: gemini-4-neon-high\n'
                '      spawn_max_depth: 2\n'
                f'      allowed_models: {json.dumps(allowed_models)}\n',
                encoding='utf-8',
            )

        def offline(label):
            assert not server.requests, (label, 'unexpected provider traffic', server.requests)
            assert not server.errors, (label, server.errors)

        def ask(selector, *, stop_at_attachment=False):
            route = [] if selector is None else ['-p', selector]
            # Allowed asks must get past route preflight to attachment loading.
            # For denied asks, omit this barrier so a misplaced gate can't hide
            # behind an unrelated attachment failure.
            local_stop = ['--file', str(root / 'absent.txt')] if stop_at_attachment else []
            argv = [str(binary), 'ask', *route, '@developer', *local_stop, 'Check route policy.']
            result = subprocess.run(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, encoding='utf-8', timeout=TIMEOUT)
            offline(argv)
            assert result.returncode > 0 and not result.stdout, (argv, result)
            return result.stderr

        def expect_permitted(selector):
            stderr = ask(selector, stop_at_attachment=True)
            assert 'ask attachment' in stderr, (selector, stderr)

        preferences(LITERAL, UNSUPPORTED)
        expect_permitted(LITERAL)
        for miss in ('ollama:qwen3.5', 'ollama:qwen3.5:9b-extra', WILDCARD_ROUTE, 'ollama'):
            stderr = ask(miss)
            assert 'allowed_models' in stderr, (miss, stderr)

        stderr = ask(None)
        assert 'unsupported provider' in stderr and 'allowed_models' not in stderr, stderr

        # The unsupported pair's presence in the allowlist cannot authorize the
        # same model under another provider.
        miss = 'ollama:gemini-4-neon-high'
        stderr = ask(miss)
        assert 'allowed_models' in stderr, (miss, stderr)

        # The real chat parser accepts the same literal selector as ask, with
        # the selector before @developer and an Ollama tag containing a colon.
        # An idle chat proves startup passed preflight without asking for a turn.
        argv = [str(binary), 'chat', '-p', LITERAL, '@developer', '--tools', 'none']
        with closing(Terminal(binary, argv, env, root, 24, 120)) as tty:
            tty.expect('Type a message', timeout=TIMEOUT)
            assert LITERAL.split(':', 1)[1] in tty.screen(), tty.screen()
            tty.send(b'/quit\r')
            tty.finish(timeout=TIMEOUT)
        offline(argv)

        preferences('ollama:*', UNSUPPORTED)
        expect_permitted(WILDCARD_ROUTE)


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve(strict=True))
    print('OK: developer route policies pass ask and chat preflight without provider traffic')
