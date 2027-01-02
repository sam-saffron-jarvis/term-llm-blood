#!/usr/bin/env python3
"""A standalone direct OpenCode Go launch through exec, edit and Web Responses."""

from contextlib import closing, contextmanager
import http.client
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, call
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from web_chat_fixture import payload


PROVIDER = 'opencode-go'
MODEL = 'future-fixture-44'
SELECTOR = PROVIDER + ':' + MODEL
KEY = 'synthetic-shared-provider-key'
WEB_TOKEN = 'synthetic-shared-web-token'
COMMAND = 'printf fixture > must-not-run'


def assert_no_secrets(data):
    if isinstance(data, str):
        data = data.encode()
    assert KEY.encode() not in data and WEB_TOKEN.encode() not in data, 'fixture bearer escaped'


def configure(f):
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
    f.env['TERM_LLM_SERVE_TOKEN'] = WEB_TOKEN
    f.token = KEY
    f.catalog = {'data': [{'id': MODEL}]}
    f.config.write_text(f'''\
default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    api_key: {KEY}
    base_url: {f.url}/v1
    model: {MODEL}
    allowed_models: [{MODEL}]
serve:
  auto_title: false
''', encoding='utf-8')
    f.config.chmod(0o600)
    assert list(f.binary.parent.iterdir()) == [f.binary]


def run(f, *args):
    result = subprocess.run([f.binary, *args], cwd=f.root, env=f.env, text=True,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
    assert_no_secrets(result.stdout + result.stderr)
    return result


def take(f):
    assert [(r['method'], r['path']) for r in f.requests] == [
        ('GET', '/v1/models'), ('POST', '/v1/chat/completions')], 'unexpected provider dispatch'
    discovery, post = f.requests
    for request in (discovery, post):
        assert request['headers'].get('authorization') == 'Bearer ' + KEY, 'wrong provider bearer'
        assert_no_secrets(json.dumps(request['body']))
    assert discovery['body'] is None and post['headers']['content-type'] == 'application/json'
    body = post['body']
    assert body['model'] == MODEL and body['stream'] is True and 'input' not in body
    assert not f.turns
    f.requests.clear()
    f.posts.clear()
    return body


def check_exec(f):
    prompt = 'Suggest a fixture marker command.'
    for flags, reason in (([], 'non-interactive'), (['--auto-pick'], 'TERM_LLM_ALLOW_AUTORUN'),
                          (['--print-only', '-p', PROVIDER + ':blocked'], 'allowed_models')):
        result = run(f, 'exec', *flags, prompt)
        assert result.returncode == 1 and reason in result.stderr and not result.stdout, result
        assert not f.requests, 'rejected exec issued provider requests'
    f.turns = [call('suggest_commands', {'suggestions': [
        {'command': COMMAND, 'explanation': 'fixture preview only', 'likelihood': 9}]})]
    result = run(f, 'exec', '--print-only', '-n', '1', '-p', SELECTOR, prompt)
    assert result.returncode == 0 and result.stdout == COMMAND + '\n', result
    assert not list(f.root.iterdir()), 'print-only suggestion was executed'
    body = take(f)
    tool, = body['tools']
    assert tool['function']['name'] == 'suggest_commands' and prompt in body['messages'][-1]['content']
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'suggest_commands'}}


def check_edit(f):
    path = f.root / TARGET
    path.write_text(BEFORE, encoding='utf-8')
    path.chmod(0o640)
    old = path.stat()
    args = ['edit', '--no-session', '--dry-run', '-p', SELECTOR, '-f', TARGET, REQUEST]

    def unchanged():
        new = path.stat()
        assert path.read_text(encoding='utf-8') == BEFORE
        assert (new.st_ino, new.st_mtime_ns, new.st_mode) == (old.st_ino, old.st_mtime_ns, old.st_mode)
        assert list(f.root.iterdir()) == [path]

    def wire():
        body = take(f)
        assert not body.get('tools') and 'tool_choice' not in body
        system, user = body['messages']
        assert system['role'] == 'system' and user['role'] == 'user'
        data = json.loads(user['content'])
        assert data['target'] == TARGET and data['request'] == REQUEST and data['snapshot'] == BEFORE
        assert data['read_only_context'] == ''

    result = run(f, *args, '--tools=all')
    assert result.returncode == 1 and not f.requests, result
    f.turns = [call('read_file', {'path': TARGET})]
    result = run(f, *args)
    assert result.returncode == 1 and 'unexpected tool call' in result.stderr and not result.stdout, result
    unchanged()
    wire()
    f.turns = [answer(PROPOSAL)]
    result = run(f, *args)
    assert result.returncode == 0 and result.stdout == EXPECTED_DIFF and not result.stderr, result
    unchanged()
    wire()


@contextmanager
def web(f):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    proc = subprocess.Popen([f.binary, 'serve', 'web', '--port', str(port), '-p', SELECTOR],
                            cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            assert proc.poll() is None, 'Web exited at launch'
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.02)
        else:
            raise AssertionError('Web did not listen')
        yield port
    finally:
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate(timeout=3)
        assert_no_secrets(err)


def post(port, data, *, bearer=WEB_TOKEN, sid='', endpoint='responses'):
    headers = {'Content-Type': 'application/json'}
    if bearer:
        headers['Authorization'] = 'Bearer ' + bearer
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
        conn.request('POST', '/ui/v1/' + endpoint, json.dumps(data).encode(), headers)
        response = conn.getresponse()
        body = response.read()
        assert_no_secrets(body)
        return response.status, response.headers, body


def check_web(f, port):
    assert post(port, payload('Reject unauthenticated.'), bearer='')[0] == 401
    assert post(port, payload('Reject wrong bearer.'), bearer=KEY)[0] == 401
    for override in ({'provider': 'other'}, {'model': 'blocked'}, {'tools': []}, {'agent': 'other'}):
        assert post(port, {**payload('Reject override.'), **override})[0] == 400
    # The separate stateless route must not gain authorization to use OpenCode Go.
    assert post(port, {'messages': [{'role': 'user', 'content': 'Reject stateless.'}]},
                endpoint='chat/completions')[0] == 503
    assert not f.requests, 'rejected Web requests reached provider'

    sid = previous = ''
    history = []
    for prompt, reply in [('Remember violet.', 'Noted violet.'), ('Which color?', 'Violet.')]:
        f.turns = [answer(reply)]
        request = dict(payload(prompt), provider=PROVIDER, model=MODEL)
        if previous:
            request['previous_response_id'] = previous
        status, headers, raw = post(port, request, sid=sid)
        assert status == 200 and headers.get_content_type() == 'text/event-stream'
        body = take(f)
        assert raw.endswith(b'data: [DONE]\n\n')
        events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b'data: {')]
        assert events[0]['type'] == 'response.created' and events[-1]['type'] == 'response.completed'
        response = events[-1]['response']
        assert response['model'] == MODEL and response['id'] != previous
        assert response['id'] == events[0]['response']['id']
        previous = response['id']
        assert ''.join(e['delta'] for e in events if e['type'] == 'response.output_text.delta') == reply
        assert headers['x-session-id'] and (not sid or headers['x-session-id'] == sid)
        sid = headers['x-session-id']
        history.append(('user', prompt))
        assert not body.get('tools') and 'tool_choice' not in body
        assert [(message['role'], message['content']) for message in body['messages']
                if message['role'] != 'system'] == history
        history.append(('assistant', reply))
        if len(history) == 2:
            # A new on-disk config must not retarget the running Web process or
            # change the policy used for the continuation's GET and POST.
            config = f.config.read_text(encoding='utf-8')
            f.config.write_text(config.replace('/v1', '/trap').replace(KEY, 'synthetic-trap-key')
                                .replace(f'[{MODEL}]', '[blocked]'), encoding='utf-8')
            # Fail an intervening lookup. That turn must neither fall back nor
            # reach inference; matching Go's incremental persistence, the user
            # message with its own client_message_id stays in history while the
            # next request still uses the original snapshot and previous_response_id.
            f.catalog_status = 503
            failed_prompt = 'Do not retain this failed turn.'
            status, _, failed = post(port, payload(failed_prompt), sid=sid)
            assert status == 200 and b'event: response.failed' in failed
            assert b'event: response.completed' not in failed
            assert [(r['method'], r['path']) for r in f.requests] == [('GET', '/v1/models')]
            assert f.requests[0]['headers']['authorization'] == 'Bearer ' + KEY and not f.posts
            f.requests.clear()
            f.catalog_status = 200
            history.append(('user', failed_prompt))

    f.turns = [call('read_file', {'path': TARGET})]
    status, _, raw = post(port, payload('Reject unsolicited tools.'), sid=sid)
    assert status == 200 and b'event: response.failed' in raw and b'response.completed' not in raw
    assert not take(f).get('tools') and BEFORE.splitlines()[0].encode() not in raw
    assert (f.root / TARGET).read_text(encoding='utf-8') == BEFORE


def check(source):
    for journey in (check_exec, check_edit, None):
        with OC(source) as f:
            configure(f)
            if journey is None:
                # There is a concrete file to protect if an unsolicited Web
                # tool call were accidentally exposed.
                (f.root / TARGET).write_text(BEFORE, encoding='utf-8')
                with web(f) as port:
                    check_web(f, port)
            else:
                journey(f)
            assert not f.requests and not f.turns
            assert list(f.binary.parent.iterdir()) == [f.binary]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('OK: standalone direct OpenCode Go print-only exec, edit preview, and authenticated Web Responses')
