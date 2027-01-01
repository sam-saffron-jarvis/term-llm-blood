#!/usr/bin/env python3
"""Direct OpenCode Go protocol boundaries using a standalone CLI and a loopback peer."""

from dataclasses import dataclass
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading
from typing import Callable

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, gem, gcall, resp, rcall
from test_model_switch_guardian import Chat, START, VERDICT


PROVIDER = 'opencode-go'
GET = ('GET', '/v1/models')
PROMPT = 'Check the synthetic policy and cancellation fixture.'
REPLY = 'Completed the synthetic policy check.'
PRIVATE_ERROR = 'synthetic-private-upstream-message'
SDK_ERROR = 'could not launch the provider SDK adapter'
CALL_ID = 'call_policy'


@dataclass(frozen=True)
class Route:
    base: str
    encode: Callable
    call: Callable

    @property
    def selector(self):
        return self.base + '-High'

    @property
    def gemini(self):
        return self.encode is gem

    def post(self, model):
        path = (f'/v1/models/{model}:streamGenerateContent?alt=sse'
                if self.gemini else '/v1/responses')
        return 'POST', path

    def wire_model(self, body, model):
        assert PROMPT in json.dumps(body), body
        if self.gemini:
            assert 'contents' in body and 'input' not in body and 'messages' not in body, body
        else:
            assert body['model'] == model and body['stream'] is True, body
            assert 'input' in body and 'messages' not in body, body

    def receipt(self, body):
        if self.gemini:
            result, = [part['functionResponse'] for message in body['contents']
                       for part in message.get('parts', []) if 'functionResponse' in part]
            assert result['id'] == CALL_ID and result['name'] == 'write_file', result
            return result['response']['output']
        result, = [item for item in body['input'] if item['type'] == 'function_call_output']
        assert result['call_id'] == CALL_ID, result
        return result['output']


ROUTES = (Route('MuSe-SpArK-Control-Fixture-44', resp, rcall),
          Route('GeMiNi-Control-Fixture-44', gem, gcall))


def configure(f, route, allowed, *, enabled=True, agent=False):
    f.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    enabled: {str(enabled).lower()}
    model: {route.selector}
    base_url: "{f.url}/v1/"
    api_key: "{f.token}"
    allowed_models: {json.dumps(allowed)}
''', encoding='utf-8')
    f.config.chmod(0o600)
    if agent:
        with f.config.open('a', encoding='utf-8') as out:
            out.write(f'''agents:
  preferences:
    developer:
      allowed_models: ["{PROVIDER}:{route.selector}"]
''')


def catalog(f, model):
    f.catalog = {'data': [{'id': '  ' + model.swapcase() + '  '}]}


def reset(f, *turns):
    f.requests.clear()
    f.posts.clear()
    f.turns[:] = turns


def argv(f, route, tools='none', agent=False):
    return [str(f.binary), 'ask', '--porcelain', '--no-spinner', '--no-session', '--no-search',
            '--skills', 'none', '--approval', 'prompt', '--tools', tools,
            '-p', f'{PROVIDER}:{route.selector}', *(['@developer'] if agent else []), PROMPT]


def trace(f, route, expected, *, reviewer_key=None):
    observed = [(r['method'], r['path']) for r in f.requests]
    assert observed == list(expected), (route.base, observed, expected)
    for r in f.requests:
        headers = r['headers']
        reviewer = reviewer_key is not None and r['path'] == '/v1/chat/completions'
        key = reviewer_key if reviewer else f.token
        assert headers.get('authorization') == f'Bearer {key}', (route.base, 'wrong credential')
        if route.gemini and r['method'] == 'POST' and not reviewer:
            assert headers.get('x-goog-api-key') == f.token, 'Gemini POST is missing its API key'
        else:
            assert 'x-goog-api-key' not in headers, 'Gemini credential sent on the wrong operation'
        assert f.token not in json.dumps(r['body']), 'direct credential leaked into request body'
        if reviewer_key:
            assert reviewer_key not in json.dumps(r['body']), 'reviewer credential leaked into request body'
        if r['method'] == 'GET':
            assert r['body'] is None, 'catalog lookup received the prompt'


def ask(f, route, label, expected, *, turns=(), pending=0, error=None, tools='none', agent=False):
    reset(f, *turns)
    r = subprocess.run(argv(f, route, tools, agent), cwd=f.root, env=f.env, text=True,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    output = r.stdout + r.stderr
    assert f.token not in output and PRIVATE_ERROR not in output, (label, 'private data leaked')
    assert SDK_ERROR not in output, (label, 'unexpected SDK fallback')
    trace(f, route, expected)
    assert len(f.turns) == pending, (label, 'wrong number of model requests served')
    if error is None:
        assert r.returncode == 0 and r.stdout.strip() == REPLY, (label, r)
    else:
        assert r.returncode != 0 and REPLY not in output, (label, r)
        assert error.lower() in output.lower(), (label, r)
    return [r['body'] for r in f.posts]


def policy(f, route):
    both = (route.selector, route.base)
    catalog(f, route.selector)
    configure(f, route, both, enabled=False)
    ask(f, route, 'disabled before discovery', (), error='disabled')
    configure(f, route, (route.base,))
    ask(f, route, 'selector denied before discovery', (), error='allowed_models')
    configure(f, route, (route.selector,))
    (literal,) = ask(f, route, 'literal selector allowed', (GET, route.post(route.selector)),
                     turns=[route.encode(REPLY)])
    route.wire_model(literal, route.selector)

    catalog(f, route.base)
    ask(f, route, 'rewritten wire ID denied by provider', (GET,), error='allowed_models')
    configure(f, route, both, agent=True)
    ask(f, route, 'rewritten wire ID denied by built-in agent', (GET,), agent=True,
        error='agent model is not permitted by allowed_models')
    catalog(f, route.selector)
    ask(f, route, 'literal still allowed by built-in agent', (GET, route.post(route.selector)),
        agent=True, turns=[route.encode(REPLY)])

    catalog(f, route.base)
    configure(f, route, both)
    (shortened,) = ask(f, route, 'rewritten wire ID explicitly allowed', (GET, route.post(route.base)),
                       turns=[route.encode(REPLY)])
    route.wire_model(shortened, route.base)


def failures(f, route):
    configure(f, route, (route.selector,))
    allowed_post = (GET, route.post(route.selector))
    secret = {'error': {'code': 429, 'message': f'{PRIVATE_ERROR} {f.token}'}}
    success = route.encode(REPLY)
    f.catalog_status = 503
    f.catalog = secret
    ask(f, route, 'failed catalog is terminal', (GET,), error='HTTP 503', turns=[success], pending=1)
    f.catalog_status = 200
    f.catalog = {'data': secret}
    ask(f, route, 'invalid catalog is terminal', (GET,), error='catalog', turns=[success], pending=1)
    catalog(f, route.selector)
    unavailable = (429, 'application/json', json.dumps(secret).encode('utf-8'))
    ask(f, route, 'preserve upstream HTTP error without retry', allowed_post,
        turns=[unavailable, success], pending=1, error='HTTP 429')

    # Serve a real protocol event but close before its completion marker.
    partial = route.encode('Partial response that must not complete.')[0]
    if route.gemini:
        del partial['candidates'][0]['finishReason']
    truncated = (200, 'text/event-stream', f'data: {json.dumps(partial)}\n\n'.encode('utf-8'))
    ask(f, route, 'truncated SSE is terminal', allowed_post,
        turns=[truncated, success], pending=1,
        error='invalid or incomplete provider response; not retried')
    ask(f, route, 'identical request succeeds with complete SSE', allowed_post, turns=[success])


def approvals(f, route):
    configure(f, route, (route.selector,))
    catalog(f, route.selector)
    expected = (GET, route.post(route.selector))
    target = f.root / 'guarded-note.txt'
    target.write_text('Keep this disposable file unchanged.\n', encoding='utf-8')
    original, before = target.read_bytes(), target.stat()
    proposal = route.call('write_file', {'path': target.name, 'content': 'Unexpected write.\n'}, ident=CALL_ID)
    (disabled,) = ask(f, route, 'unsolicited call cannot enable tools', expected,
                      turns=[proposal], error='tools are disabled')
    assert not disabled.get('tools')
    assert target.read_bytes() == original, 'unsolicited call modified fixture file'
    first, follow_up = ask(f, route, 'write still needs explicit approval', (*expected, expected[-1]),
                           tools='write_file', turns=[proposal, route.encode(REPLY)])
    assert 'write_file' in json.dumps(first['tools']), 'write was not advertised'
    assert 'interactive approval required' in route.receipt(follow_up).lower()
    after = target.stat()
    assert target.read_bytes() == original and (after.st_ino, after.st_mtime_ns) == (
        before.st_ino, before.st_mtime_ns), 'denied write modified fixture file'


def guardian(f, route):
    configure(f, route, (route.selector,))
    catalog(f, route.selector)
    reviewer_model = 'synthetic-reviewer-model'
    reviewer_key = 'synthetic-reviewer-key'
    with f.config.open('a', encoding='utf-8') as out:
        out.write(f'''  reviewer:
    type: openai_compatible
    model: {reviewer_model}
    base_url: {f.url}/v1
    api_key: {reviewer_key}
guardian:
  provider: reviewer
  model: {reviewer_model}
  timeout_seconds: 5
''')
    target = f.root / 'guardian-denied.txt'
    proposal = route.call('write_file', {'path': target.name, 'content': 'Unexpected write.\n'}, ident=CALL_ID)
    reset(f, proposal, answer(json.dumps(VERDICT)), route.encode(REPLY))
    args = [str(f.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', f'{PROVIDER}:{route.selector}']
    with Chat(args, dict(f.env, TERM='xterm-256color'), f.root) as chat:
        chat.expect('Type a message', idle_model=route.selector, timeout=5)
        chat.send(PROMPT)
        chat.expect(REPLY, idle_model=route.selector, timeout=8)
        chat.quit()
    post = route.post(route.selector)
    trace(f, route, (GET, post, ('POST', '/v1/chat/completions'), post), reviewer_key=reviewer_key)
    assert not f.turns and not target.exists(), 'Guardian-denied write was not contained'
    _, review, follow_up = (post['body'] for post in f.posts)
    assert review['model'] == reviewer_model and not review.get('tools')
    assert START in json.dumps(review['messages']) and START not in json.dumps(follow_up)
    assert route.receipt(follow_up).startswith('Error [PERMISSION_DENIED]: guardian denied this action: ')


def cancellation(f, route):
    configure(f, route, (route.selector,))
    catalog(f, route.selector)
    expected = (GET, route.post(route.selector))
    arrived, release = threading.Event(), threading.Event()
    # OC sends raw tuples; block at body send after the model POST is recorded.
    # SIGINT must stop the outstanding call while the peer is still blocked.
    class DelayedBody(bytes):
        def __len__(self):
            arrived.set()
            release.wait(8)
            return super().__len__()

    event = f'data: {json.dumps(route.encode(REPLY)[0])}\n\n'.encode('utf-8')
    reset(f, (200, 'text/event-stream', DelayedBody(event)))
    with subprocess.Popen(argv(f, route), cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            assert arrived.wait(4), (route.base, 'model POST did not reach the fixture')
            proc.send_signal(signal.SIGINT)
            out, err = proc.communicate(timeout=3)
            assert proc.returncode == 0 and not out, (route.base, 'interrupted ask completed')
            assert f.token not in err and SDK_ERROR not in err
            trace(f, route, expected)
        finally:
            release.set()
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=2)

    ask(f, route, 'fresh control after cancellation', expected, turns=[route.encode(REPLY)])


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for route in ROUTES:
        with OC(sys.argv[1]) as f:
            assert list(f.binary.parent.iterdir()) == [f.binary]
            assert not f.binary.is_symlink() and not f.binary.samefile(sys.argv[1])
            f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
            for check in (policy, failures, approvals, guardian, cancellation):
                check(f, route)
    print('PASS: direct Responses and Gemini policy, failures, approval, Guardian and cancellation')


if __name__ == '__main__':
    main()
