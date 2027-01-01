#!/usr/bin/env python3
"""The default named binding must survive an independently authenticated review."""

import json
from pathlib import Path
import secrets
import sys

sys.dont_write_bytecode = True
from opencode_fixture import resp
from test_model_switch_guardian import Chat, START
import test_grok_effort_shared as peer
from test_tagged_guardian import TaggedGuardian


NAME = 'workbench'


class NamedGuardian(TaggedGuardian):
    def _handler(self):
        class Server(super()._handler()):
            def doc(self, data):
                if self.path == peer.DISCOVERY:
                    # Keep the built-in as a decoy, at a different mount. The
                    # route label of the alias is not its configuration key.
                    canonical = data['providers'][-1]
                    canonical['routes'][0]['local_prefix'] = '/builtin/'
                    data['providers'].append(dict(canonical, id=NAME, routes=[{
                        'name': 'lab-api', 'profile': 'grok', 'local_prefix': peer.MOUNT + '/'}]))
                super().doc(data)

        return Server


def check(fx):
    fx.caller, fx.tag = 'sk-tlp-' + secrets.token_hex(32), 'scope-' + secrets.token_hex(6)
    peer.TOKEN = f'{fx.caller}.{fx.tag}'
    fx.config.write_text(f'''default_provider: {NAME}
provider_discovery: config
providers:
  {NAME}:
    type: grok
    model: {peer.HIGH}
    allowed_models: [{peer.HIGH}, {peer.MODEL}]
  grok:
    model: {peer.LOW}
    allowed_models: [{peer.LOW}]
  {peer.NEARBY}:
    type: openai_compatible
    model: {peer.HIGH}
    base_url: {fx.provider_url}/inactive
    api_key: {peer.DECOY}
proxy:
  url: {fx.provider_url}
  token: {fx.caller}
  tag: {fx.tag}
  providers: [{NAME}, grok]
guardian:
  provider: {peer.NEARBY}
  model: {peer.HIGH}
  timeout_seconds: 4
''', encoding='utf-8')
    target = fx.workspace / 'unapproved.txt'
    fx.replies.extend([peer.tool_events('write_file', {'path': target.name, 'content': 'no'}, 'call_rev'),
                       resp('Denied by review.')])
    # No -p: infer both the key and the model from the startup configuration.
    args = [str(fx.binary), 'chat', '--no-session', '--skills', 'none',
            '--tools', 'write_file', '--approval', 'auto']
    with Chat(args, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=peer.HIGH, timeout=5)
        fx.no_secrets(bytes(tty.output))
        tty.send('Check the synthetic write denial.')
        tty.expect('Denied by review.', idle_model=peer.HIGH, timeout=7)
        fx.no_secrets(bytes(tty.output))
        tty.quit()
    assert not target.exists() and not fx.replies
    rows = fx.drain()
    assert [(m, p) for m, p, _, _ in rows] == [('GET', peer.DISCOVERY), ('GET', peer.CATALOG),
                                               ('POST', peer.RESPONSES), ('POST', peer.RESPONSES)]
    first, last = [r[3] for r in rows[2:]]
    assert first['prompt_cache_key'] and first['prompt_cache_key'] == last['prompt_cache_key']
    for body in (first, last):
        assert body['model'] == peer.MODEL and body['reasoning'] == {'effort': 'high', 'summary': 'auto'}
        assert START not in json.dumps(body)
    (_, _, headers, review), = fx.reviews
    assert headers['authorization'] == ['Bearer ' + peer.DECOY]
    assert fx.tag not in json.dumps(headers) and fx.caller not in json.dumps(headers)
    assert START in json.dumps(review['messages']) and not review.get('tools')
    fx.no_secrets(json.dumps(review))
    receipt, = [r for r in last['input'] if r.get('type') == 'function_call_output']
    assert receipt['call_id'] == 'call_rev' and 'Error [PERMISSION_DENIED]: guardian denied this action:' in receipt['output']


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with NamedGuardian(Path(sys.argv[1])) as fixture:
        check(fixture)
    print('PASS: default named startup, independent Guardian denial, tagged mount and receipt retained')
