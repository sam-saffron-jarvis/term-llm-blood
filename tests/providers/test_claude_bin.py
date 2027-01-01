#!/usr/bin/env python3
"""Native claude-bin: one Claude Code child per turn, with Blood's own tools."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import claude_peer
from chat_driver import Chat
from chatgpt_driver import GPT
from guardian_fixture import ALLOW, DENY

BINARY = Path(sys.argv[1]).resolve(strict=True)
SHELL = ['shell', {'command': 'printf x >> count.txt; printf CLAUDE_TOOL_RAN'}]
TOKEN = 'synthetic-scoped-token-1234'
ALIAS = 'sk-ant-oat01-tlv2-synthetic_alias'


def text(result):
    return ''.join(part.get('text', '') for part in result['content'])


def option(launch, flag):
    return launch['args'][launch['args'].index(flag) + 1]


def gone(pid):
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(.02)
    return False


class Home:
    """A private home with the synthetic Claude Code first on PATH."""

    def __init__(self, replies, config=''):
        self._tmp = tempfile.TemporaryDirectory(prefix='blood-claude-')
        self.root = Path(self._tmp.name).resolve()
        self.bin = self.root / 'bin'
        self.temp = self.root / 'tmp'
        for directory in (self.bin, self.temp):
            directory.mkdir(mode=0o700)
        claude_peer.install(self.bin, replies)
        self.config = self.root / 'config.yaml'
        self.config.write_text('default_provider: claude-bin\n' + config, encoding='utf-8')
        self.env = dict(HOME=str(self.root), PATH=f'{self.bin}:/usr/bin:/bin', TMPDIR=str(self.temp),
                        XDG_CONFIG_HOME=str(self.root / '.config'), XDG_CACHE_HOME=str(self.root / 'cache'),
                        TERM='dumb', NO_COLOR='1', LC_ALL='C.UTF-8', TERM_LLM_SKIP_UPDATE_CHECK='1',
                        TERM_LLM_CONFIG=str(self.config))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._tmp.cleanup()

    def ask(self, *args):
        return subprocess.run([str(BINARY), '--no-session', 'ask', '--porcelain', '--no-spinner', '--no-search',
                               '--skills', 'none', *args], cwd=self.root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)

    def events(self, kind=None):
        return claude_peer.events(self.bin, kind)

    def clean(self):
        assert not list(self.temp.iterdir()), 'the bridge configuration was left behind'
        assert all(gone(launch['pid']) for launch in self.events('launch')), 'Claude Code was left running'


def check_tools():
    script = [[{'calls': [SHELL, ['read_file', {'path': 'note.txt'}]]},
               {'calls': [['read_file', {'path': 'note.txt'}]]},
               {'calls': [['not_offered', {}]]},
               {'text': 'FINISHED'}]]
    config = 'providers:\n  claude-bin:\n    env: {EXTRA: "${BASE}-x", CLAUDE_CODE_DISABLE_CRON: "0"}\n'
    with Home(script, config) as h:
        (h.root / 'note.txt').write_text('NOTE_BODY\n')
        h.env.update(ANTHROPIC_API_KEY='synthetic-key', CLAUDE_CODE_SIMPLE='1', BASE='base')
        result = h.ask('-p', 'claude-bin:opus-high', '--tools', 'shell,read_file', '--yolo', 'Use the tools.')
        assert result.returncode == 0 and result.stdout.strip() == 'FINISHED', (result, h.events())
        launch, = h.events('launch')  # Every round used the same child.
        args, env = launch['args'], launch['env']
        assert option(launch, '--tools') == '' and option(launch, '--setting-sources') == ''
        assert option(launch, '--model') == 'opus' and env['CLAUDE_CODE_EFFORT_LEVEL'] == 'high'
        assert '--strict-mcp-config' in args and '--resume' not in args
        assert json.loads(option(launch, '--settings')) == {'disableAllHooks': True}
        assert 'ANTHROPIC_API_KEY' not in env and 'CLAUDE_CODE_SIMPLE' not in env
        assert env['EXTRA'] == 'base-x' and env['CLAUDE_CODE_DISABLE_CRON'] == '1'
        assert env['ENABLE_TOOL_SEARCH'] == 'false' and env['MAX_MCP_OUTPUT_TOKENS'] == '200000'
        assert Path(launch['cwd']).resolve() == h.root
        assert h.events('config')[0]['mode'] == '0o600' and not h.events('unauthorized')
        tools, = h.events('tools')
        assert {t['name'] for t in tools['tools']} == {'shell', 'read_file'}
        results = {e['id']: e['result'] for e in h.events('result')}
        assert (h.root / 'count.txt').read_text() == 'x', 'an approved call must run exactly once'
        assert 'CLAUDE_TOOL_RAN' in text(results['toolu_0_1']) and 'NOTE_BODY' in text(results['toolu_0_2'])
        assert 'NOTE_BODY' in text(results['toolu_0_3'])
        assert results['toolu_0_4']['isError'] and 'not available' in text(results['toolu_0_4'])
        h.clean()


def check_without_tools():
    with Home([[{'text': 'PLAIN'}]]) as h:
        result = h.ask('--tools', 'none', 'Hello')
        assert result.returncode == 0 and result.stdout.strip() == 'PLAIN', result
        launch, = h.events('launch')
        assert '--mcp-config' not in launch['args'] and option(launch, '--max-turns') == '1'
        h.clean()


def check_failures():
    for step, reason in (({'fail': 'Not logged in · Please run /login'}, 'run `claude`, sign in'),
                         ({'fail': 'Overloaded'}, 'claude API error: Overloaded'),
                         ({'stderr': "error: option '--thinking-display' is unknown"}, 'thinking_summaries'),
                         ({'stderr': 'error: broken install'}, 'error: broken install')):
        with Home([[step]]) as h:
            result = h.ask('--tools', 'none', 'Hello')
            assert result.returncode and not result.stdout and reason in result.stderr, (step, result)
            assert len(h.events('launch')) == 1, 'a failed request must not be sent again'
            h.clean()
    with Home([]) as h:
        (h.bin / 'claude').unlink()
        result = h.ask('--tools', 'none', 'Hello')
        assert result.returncode and 'not installed' in result.stderr, result


def check_approval(verdict, allowed):
    with GPT() as g, Home([[{'calls': [SHELL]}, {'text': 'FINISHED'}]]) as h:
        config = g.config.read_text(encoding='utf-8').replace(g.token, TOKEN)
        g.token = TOKEN
        g.config.write_text(config, encoding='utf-8')
        target = g.root / 'count.txt'
        alive = []

        class Reviews(list):
            def append(self, request):
                launch, = h.events('launch')
                os.kill(launch['pid'], 0)  # Claude waits while the call is reviewed.
                alive.append(not target.exists())
                super().append(request)

        g.requests = Reviews()
        g.turns = [verdict]
        g.env.update(PATH=h.env['PATH'], TMPDIR=h.env['TMPDIR'], TERM_LLM_SKIP_UPDATE_CHECK='1')
        result = g.run('ask', '-p', 'claude-bin:haiku', '--no-session', '--porcelain', '--no-spinner', '--no-search',
                       '--skills', 'none', '--tools', 'shell', '--approval', 'auto', 'Append x once.', timeout=40)
        assert result.returncode == 0 and result.stdout.strip() == b'FINISHED', (result, h.events())
        assert alive == [True] and len(h.events('launch')) == 1
        answer, = h.events('result')
        if allowed:
            assert target.read_text() == 'x' and 'CLAUDE_TOOL_RAN' in text(answer['result'])
        else:
            assert not target.exists(), 'a denied action ran'
            assert 'PERMISSION_DENIED' in text(answer['result']), answer
        h.clean()


def check_chat():
    with Home([[{'text': 'FIRST'}], [{'text': 'SECOND'}], [{'text': 'THIRD'}]]) as h:
        env = dict(PATH=h.env['PATH'], TMPDIR=h.env['TMPDIR'])
        with Chat(args=('-p', 'claude-bin:sonnet', '--tools', 'none', '--no-search'), env=env) as s:
            s.send('one\r')
            s.expect('FIRST')
            s.expect_idle()
            s.send('two\r')
            s.expect('SECOND')
            s.expect_idle()
            s.send('/new\r')
            s.read(.5)
            s.send('three\r')
            s.expect('THIRD')
        first, second, third = h.events('launch')
        assert '--resume' not in first['args'] and option(second, '--resume') == 'session-0'
        assert '--resume' not in third['args'], 'a new chat must not continue the old session'
        sent = [json.dumps(e['message']) for e in h.events('prompt')]
        assert 'two' in sent[1] and 'FIRST' not in sent[1] and '"one' not in sent[1]
        assert 'two' not in sent[2] and 'conversation_history' not in sent[2]
        h.clean()


CA_CONFIG = '''[req]
distinguished_name = dn
x509_extensions = ca
prompt = no
[dn]
CN = synthetic proxy CA
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign
extendedKeyUsage = serverAuth
nameConstraints = critical,@names
[names]
permitted;DNS.0 = api.anthropic.com
permitted;DNS.1 = platform.claude.com
excluded;DNS.0 = .api.anthropic.com
excluded;DNS.1 = .platform.claude.com
excluded;IP.0 = 0.0.0.0/0.0.0.0
excluded;IP.1 = ::/::
'''


def make_ca(directory):
    config = directory / 'ca.cnf'
    config.write_text(CA_CONFIG, encoding='utf-8')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                    '-days', '30', '-config', str(config), '-keyout', str(directory / 'ca.key'),
                    '-out', str(directory / 'ca.pem')], check=True, capture_output=True)
    return (directory / 'ca.pem').read_text(encoding='ascii')


class Proxy:
    """Discovery and worker metadata only. It has no inference endpoint."""

    def __init__(self, pem, **changes):
        self.seen = []
        self.status = changes.pop('status', 200)
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                owner.seen.append((self.path, self.headers['Authorization']))
                status, document = 404, {}
                if self.path == '/_proxy/client/v2/providers':
                    status, document = 200, {'revision': 1, 'providers': [{
                        'id': 'claude-bin', 'family': 'inference', 'config': {'type': 'claude-bin'}, 'routes': [{
                            'name': 'claude', 'profile': 'claude-bin', 'local_prefix': '/team/claude/'}]}]}
                elif self.path == '/team/claude/.well-known/term-llm/claude-proxy':
                    status, document = owner.status, owner.metadata
                body = json.dumps(document).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.metadata = {'protocol_version': 2, 'token_mode': 'vault', 'route': 'claude',
                         'hosts': ['api.anthropic.com', 'platform.claude.com'], 'proxy_url': self.origin,
                         'certificate_pem': pem, 'access_placeholder': ALIAS, 'scopes': 'user:inference', **changes}
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def check_proxy(pem):
    metadata = '/team/claude/.well-known/term-llm/claude-proxy'
    for scoped in (False, True):
        with Proxy(pem) as p, Home([[{'text': 'PROXIED'}]]) as h:
            if scoped:
                h.config.write_text(f'providers:\n  claude-bin:\n    proxy: {{url: "{p.origin}/team/claude", token: {TOKEN}}}\n')
            else:
                h.config.write_text(f'proxy: {{url: "{p.origin}", token: {TOKEN}}}\n')
            h.env.update(ANTHROPIC_BASE_URL='https://elsewhere.invalid', CLAUDE_CODE_OAUTH_TOKEN='personal', NO_PROXY='*')
            result = h.ask('-p', 'claude-bin:haiku', '--tools', 'none', 'Hello')
            assert result.returncode == 0 and result.stdout.strip() == 'PROXIED', result
            paths = [path for path, auth in p.seen if auth == f'Bearer {TOKEN}']
            assert paths == ([metadata] if scoped else ['/_proxy/client/v2/providers', metadata]), p.seen
            launch, = h.events('launch')
            env = launch['env']
            assert launch['secret'] == ALIAS and ALIAS not in json.dumps([env, launch['args']])
            assert TOKEN not in json.dumps(launch['args'])
            assert env['HTTPS_PROXY'] == p.origin.replace('://', f'://claude:{TOKEN}@')
            assert env['NO_PROXY'] == 'localhost,127.0.0.1,::1' and env['CLAUDE_CODE_OAUTH_SCOPES'] == 'user:inference'
            assert 'ANTHROPIC_BASE_URL' not in env and 'CLAUDE_CODE_OAUTH_TOKEN' not in env
            state = Path(env['CLAUDE_CONFIG_DIR'])
            assert state.parent == h.root / 'cache' / 'term-llm' / 'claude-proxy-v2'
            assert state.stat().st_mode & 0o777 == 0o700
            assert json.loads((state / 'settings.json').read_text()) == {'forceLoginMethod': 'claudeai'}
            assert Path(env['NODE_EXTRA_CA_CERTS']).read_text() == pem
            h.clean()
    # Nothing may start, and so nothing may use the personal login, without a valid route.
    for changes, reason in (({'status': 409}, 'no connected Claude subscription'), ({'status': 401}, 'rejected'),
                            ({'status': 500}, 'unavailable'), ({'hosts': ['api.anthropic.com']}, 'invalid'),
                            ({'proxy_url': 'http://127.0.0.1:1'}, 'invalid'), ({'certificate_pem': 'x'}, 'invalid'),
                            ({'access_placeholder': 'sk-ant-oat01-real'}, 'invalid')):
        with Proxy(pem, **changes) as p, Home([[{'text': 'DIRECT'}]]) as h:
            h.config.write_text(f'proxy: {{url: "{p.origin}", token: {TOKEN}}}\n')
            result = h.ask('-p', 'claude-bin:haiku', '--tools', 'none', 'Hello')
            assert result.returncode and reason in result.stderr and TOKEN not in result.stderr, (changes, result)
            assert not h.events(), (changes, 'Claude Code started without an authorized route')


if __name__ == '__main__':
    check_tools()
    check_without_tools()
    check_failures()
    check_approval(ALLOW, True)
    check_approval(DENY, False)
    check_chat()
    with tempfile.TemporaryDirectory(prefix='blood-claude-ca-') as temporary:
        check_proxy(make_ca(Path(temporary)))
    print('OK: claude-bin tools, approvals, failures, resume and scoped proxy')
