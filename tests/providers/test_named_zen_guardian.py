#!/usr/bin/env python3
"""A separate Guardian denial must survive the named Zen tool loop."""

import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from web_agent_fixture import receipt
from opencode_fixture import answer, call
from test_model_switch_guardian import Chat, START, VERDICT, sse
from test_named_zen_shared import CHAT, DISCOVERY, MODEL, PIN, Scoped


class Guarded(Scoped):
    def _setup(self, root):
        super()._setup(root)
        self.reviews = []
        self.key = 'synthetic-independent-review-key'
        yaml = self.config.read_text(encoding='utf-8')
        yaml = yaml.replace('providers:\n', f'''providers:
  independent-review:
    type: openai_compatible
    model: review-only
    base_url: {self.provider_url}/review
    api_key: {self.key}
''', 1)
        self.config.write_text(yaml + '''guardian:
  provider: independent-review
  model: review-only
  timeout_seconds: 4
''', encoding='utf-8')

    def _handler(self):
        fx = self

        class Peer(super()._handler()):
            def do_POST(self):
                if self.path != '/review/chat/completions':
                    return super().do_POST()
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1_048_576:
                    return self.deny()
                headers = self.record(fx.reviews, json.loads(self.rfile.read(size)))
                if (len(fx.trace) != 2 or len(fx.reviews) != 1 or
                        headers.get('authorization') != ['Bearer ' + fx.key]):
                    return self.deny()
                self.reply(200, sse({'content': json.dumps(VERDICT)}), 'text/event-stream')

        return Peer


def check(fx):
    target = fx.workspace / 'refused.txt'
    args = {'path': target.name, 'content': 'not authorized'}
    reply = 'Independent review denied the proposed change.'
    fx.replies.extend([call('write_file', args, 'call_review'), answer(reply)])
    argv = [str(fx.binary), 'chat', '-p', PIN, '--no-session', '--skills', 'none',
            '--tools', 'write_file', '--approval', 'auto']
    with Chat(argv, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=MODEL, timeout=5)
        tty.send('Exercise a denial in this temporary workspace. Do not write.')
        tty.expect(reply, idle_model=MODEL, timeout=7)
        tty.quit()
        fx.no_secrets(bytes(tty.output))
        assert fx.key.encode() not in tty.output
    assert not target.exists() and not fx.replies
    (_, _, _, review), = fx.reviews
    assert review['model'] == 'review-only' and not review.get('tools')
    assert START in json.dumps(review['messages']) and fx.tag not in json.dumps(fx.reviews)
    fx.no_secrets(json.dumps(fx.reviews))
    assert [(m, p) for m, p, _, _ in fx.trace] == [
        ('GET', DISCOVERY), ('POST', CHAT), ('POST', CHAT)]
    assert fx.key not in json.dumps(fx.trace) and START not in json.dumps(fx.trace)
    for _, _, headers, body in fx.trace:
        assert headers.get('authorization') == [fx.bearer]
        fx.no_secrets(json.dumps(body))
        if body:
            assert body['model'] == MODEL and body['stream'] is True
    output = receipt(fx.trace[-1][-1]['messages'], 'call_review', 'write_file', args)
    assert 'Error [PERMISSION_DENIED]: guardian denied this action:' in output
    fx.trace.clear()


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Guarded(Path(sys.argv[1]), 'Zen.Review-1') as fixture:
        check(fixture)
    print('PASS: independent Guardian denial returned only to the selected Zen tool loop')
