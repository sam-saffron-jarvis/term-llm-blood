"""A denied scoped agy bootstrap must not launch agy, even without the SDK."""

import json
from pathlib import Path
import shutil
import sys

from chatgpt_driver import DISCOVERY_PATH, GPT


MODEL = 'gemini-4-neon-high'
MOUNT = '/scoped/agy-bin/'
BOOTSTRAP = MOUNT + '.well-known/term-llm/agy-proxy'
DENIED = 'synthetic-bootstrap-denied'

# The shared peer logs entry before inspecting argv, including --version, and
# requires the exact model config setter before accepting a direct prompt.
PEER = Path(__file__).resolve().parents[1] / 'support' / 'acp_peer.py'


def check(selection, delegated):
    with GPT() as g:
        paths = []
        g.token = 'sk-tlp-synthetic-never-live-test-123456'
        g.discovery['providers'].append(dict(id='agy-bin', family='inference', routes=[
            dict(name='agy-bin', profile='agy-bin', local_prefix=MOUNT)]))

        def get(handler):
            paths.append(handler.path)
            if handler.path not in (DISCOVERY_PATH, BOOTSTRAP):
                handler.reject(404, 'unexpected GET path')
            elif handler.valid(handler.path):
                if handler.path == DISCOVERY_PATH:
                    handler.reply(200, [json.dumps(g.discovery).encode()])
                else:
                    handler.reply(403, [json.dumps({'error': DENIED}).encode()])

        g.server.RequestHandlerClass.do_GET = get
        bin_dir = g.root / 'bin'
        bin_dir.mkdir(mode=0o700)
        g.binary = str(shutil.copy2(g.binary, bin_dir / 'term-llm'))
        assert not (bin_dir / 'term-llm-provider-sdk').exists()
        peer = bin_dir / 'agy'
        shutil.copyfile(PEER, peer)
        peer.chmod(0o700)
        g.env.update(PATH=str(bin_dir), TMPDIR=str(g.root), TERM_LLM_SKIP_UPDATE_CHECK='1')
        g.config.write_text(f'''default_provider: agy-bin
providers:
  agy-bin: {{model: {MODEL}}}
proxy:
  url: http://127.0.0.1:{g.server.server_port}
  token: {g.token}
{selection}
''', encoding='utf-8')
        result = g.run('--no-session', 'ask', '-p', f'agy-bin:{MODEL}', '--text',
                       '--no-spinner', '--no-search', '--no-web-fetch', '--tools', 'none',
                       'hello', timeout=20)
        output = result.stdout + result.stderr
        assert g.token.encode() not in output and DENIED.encode() not in output, 'private output leaked'
        assert not g.headers, 'unexpected proxy POST'
        launches = bin_dir / 'launches'
        if delegated:
            assert paths == [DISCOVERY_PATH, BOOTSTRAP], (selection, 'unexpected GET sequence')
            assert result.returncode > 0 and not result.stdout, (selection, result.returncode)
            assert not launches.exists(), 'agy launched despite bootstrap rejection'
        else:
            assert BOOTSTRAP not in paths, (selection, 'direct mode attempted bootstrap')
            assert result.returncode == 0 and result.stdout.strip() == b'FINISHED', selection
            events = (bin_dir / 'events').read_text(encoding='utf-8').splitlines()
            assert events.count('session/prompt') == 1, (selection, 'unexpected prompt count')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for policy, delegated in [('  providers: [agy-bin]', True), ('', True),
                              ('  direct: [agy-bin]', False), ('  providers: []', False),
                              ('  providers: [chatgpt]', False)]:
        check(policy, delegated)
    print('OK: SDK-free agy discovery, scoped 403, no fallback, and direct controls')
