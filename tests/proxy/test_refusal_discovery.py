"""Discovery negotiates refusal settings and never advertises an ungranted target."""

from contextlib import closing
import http.client
import json
import sys

from proxy_fixture import Proxy


PATH = '/_proxy/client/v2/providers'
CAP = 'X-Term-LLM-Proxy-Capabilities'


def discover(p, token, *caps):
    with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as conn:
        conn.putrequest('GET', PATH)
        conn.putheader('Authorization', 'Bearer ' + token)
        for cap in caps:
            conn.putheader(CAP, cap)
        conn.endheaders()
        response = conn.getresponse()
        assert response.status == 200, response.status
        assert response.getheader('Vary') == CAP
        return {row['id']: row for row in json.load(response)['providers']}


def configuration(p):
    original = p.cfg.read_text()
    return original.replace('  openai: {label: Local}', '''  openai:
    label: Local
    client:
      model: main
      on_refusal: {cyber: backup:alternate, policy: false, default: backup}
      models:
        - id: main
          on_refusal: {cyber: backup:alternate}
        - id: keep
          on_refusal: {}
        - id: plain
      headers: {X-Operator-Only: private-fixture}
  backup: {label: Backup, client: {model: secondary}}''') + f'''  - name: secondary
    provider: backup
    profile: openai
    local_prefix: /backup/
    upstream: http://127.0.0.1:{p.up.server_port}/v1
    allow_insecure_http: true
    enabled: true
    caller_auth: {{header: Authorization, prefix: "Bearer "}}
    set_headers:
      Authorization: {{secret: llm, prefix: "Bearer "}}
    allow: ["POST =/responses"]
'''


def test_projection(binary):
    p = Proxy(binary)
    p.cfg.write_text(configuration(p))
    with p:
        both = p.issue('both', ['openai', 'backup'])['token']
        source = p.issue('source', ['openai'])['token']
        original = {'cyber': 'backup:alternate', 'policy': 'off', 'default': 'backup'}
        older = discover(p, both, 'stall-guard', 'ON-REFUSAL, on-refusal-other')['openai']['config']
        assert older == {'model': 'main', 'models': ['main', 'keep', 'plain']}, older
        full = discover(p, both, 'stall-guard', 'other, on-refusal')['openai']['config']
        assert full['on_refusal'] == original and 'headers' not in full, full
        assert full['models'] == [
            {'id': 'main', 'on_refusal': {'cyber': 'backup:alternate'}},
            {'id': 'keep', 'on_refusal': {'default': 'off'}}, 'plain'], full
        rows = discover(p, source, 'on-refusal')
        filtered = rows['openai']['config']
        assert 'backup' not in rows
        assert filtered['on_refusal'] == {key: 'off' for key in original}, filtered
        assert filtered['models'][0]['on_refusal'] == {'cyber': 'off'}, filtered
        assert not p.seen, p.seen
        # The denied request cannot reach the ungranted route.
        assert p.api('POST', '/backup/responses', {'model': 'secondary'}, token=source)[0] == 403
        assert not p.seen, p.seen
        for _ in range(2):
            saved = p.state()['config']['providers']['openai']['client']
            assert saved['on_refusal'] == original and saved['models'] == full['models'], saved
            assert discover(p, both, 'on-refusal')['openai']['config'] == full
            p.stop()
            p.start()


def test_validation(binary):
    for replacement, expected in (
        ('openai', 'on_refusal.default: target "openai" is the same model it is configured on'),
        ('{unexpected: backup}', 'unknown on_refusal key "unexpected"; expected cyber, policy, or default'),
        ('{policy: true}', 'on_refusal.policy must be off, false, or a non-empty provider[:model] target'),
        ('backup:', 'on_refusal.default: invalid target "backup:": model must be non-empty without whitespace'),
    ):
        p = Proxy(binary)
        draft = configuration(p).replace('{cyber: backup:alternate, policy: false, default: backup}', replacement)
        p.cfg.write_text(draft if replacement != 'backup:' else draft.replace('on_refusal: backup:', 'on_refusal: "backup:"'))
        try:
            p.start()
        except RuntimeError as err:
            assert expected in str(err), err
            assert not p.seen
        else:
            raise AssertionError('invalid rule was accepted')
        finally:
            p.__exit__()


def test_http_refusal(binary, sharded=False):
    p = Proxy(binary)
    p.cfg.write_text(p.cfg.read_text().replace('POST =/chat/completions', 'POST =/responses'))
    if sharded:
        p.env['TERM_PROXY_SHARDS'] = '1'

    def post(handler):
        request = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
        if request['model'] == 'refused':
            response = {'error': {'code': 'cyber_policy', 'message': f'Flagged for a fixture: {p.key}',
                                  'unrelated': 'operator-only-fixture'}}
        else:
            response = {'error': {'code': 'invalid_prompt', 'message': 'The prompt was not flagged.'}}
        wire = json.dumps(response).encode()
        handler.send_response(403)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(wire)))
        handler.end_headers()
        handler.wfile.write(wire)

    p.up.RequestHandlerClass.do_POST = post
    with p:
        token = p.issue()['token']
        status, body = p.api('POST', '/local/responses', {'model': 'refused'}, token=token)
        assert status == 403 and body == {'error': {'code': 'cyber_policy',
                                                    'message': 'Flagged for a fixture: [redacted]'}}, (status, body)
        status, body = p.api('POST', '/local/responses', {'model': 'ordinary'}, token=token)
        assert status == 403 and body == {'error': 'proxy request unavailable or not permitted'}, (status, body)


if __name__ == '__main__':
    test_projection(sys.argv[1])
    test_validation(sys.argv[1])
    test_http_refusal(sys.argv[1])
    test_http_refusal(sys.argv[1], sharded=True)
