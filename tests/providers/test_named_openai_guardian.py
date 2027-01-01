#!/usr/bin/env python3
"""An independently authenticated Guardian denial survives named Responses replay."""

import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from test_model_switch_guardian import Chat, START, VERDICT, sse
from test_named_openai_shared import DISCOVERY, MODEL, RESPONSES, Shared, resp, tool_events


class Guarded(Shared):
    def _setup(self, root):
        super()._setup(root)
        self.review_key = 'synthetic-guardian-review-key'
        self.reviews = []
        config = self.config.read_text(encoding='utf-8')
        config = config.replace('providers:\n', f'''providers:
  local-review:
    type: openai_compatible
    model: {MODEL}
    base_url: {self.provider_url}/review
    api_key: {self.review_key}
''', 1)
        self.config.write_text(config + f'''guardian:
  provider: local-review
  model: {MODEL}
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
                body = json.loads(self.rfile.read(size))
                headers = self.record(fx.reviews, body)
                if (len(fx.trace) != 2 or len(fx.reviews) != 1 or
                        headers.get('authorization') != ['Bearer ' + fx.review_key]):
                    return self.deny()
                self.reply(200, sse({'content': json.dumps(VERDICT)}), 'text/event-stream')

        return Peer


def check(fx):
    target = fx.workspace / 'refused.txt'
    args = {'path': target.name, 'content': 'not authorized'}
    answer = 'Denied by the separate reviewer.'
    fx.replies.extend([tool_events('write_file', args, 'call_guarded'), resp(answer)])
    argv = [str(fx.binary), 'chat', '--no-session', '--skills', 'none',
            '--tools', 'write_file', '--approval', 'auto']
    with Chat(argv, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=MODEL, timeout=5)
        tty.send('Test the denial receipt in the disposable workspace.')
        tty.expect(answer, idle_model=MODEL, timeout=7)
        tty.quit()
        fx.no_secrets(bytes(tty.output))
        assert fx.review_key.encode() not in tty.output
    assert not target.exists() and not fx.replies
    (_, _, headers, review), = fx.reviews
    assert START in json.dumps(review['messages']) and not review.get('tools')
    assert review['model'] == MODEL and fx.tag not in json.dumps(fx.reviews)
    fx.no_secrets(json.dumps([headers, review]))
    assert [(m, p) for m, p, _, _ in fx.trace] == [
        ('GET', DISCOVERY), ('POST', RESPONSES), ('POST', RESPONSES)]
    for _, _, headers, body in fx.trace:
        assert headers.get('authorization') == [fx.bearer]
        assert fx.review_key not in json.dumps(headers) and START not in json.dumps(body)
        fx.no_secrets(json.dumps(body))
        if body:
            assert body['model'] == MODEL and body['store'] is False
    receipt, = [row for row in fx.trace[-1][-1]['input'] if row.get('type') == 'function_call_output']
    assert receipt['call_id'] == 'call_guarded' and 'Error [PERMISSION_DENIED]: guardian denied this action:' in receipt['output']
    fx.trace.clear()


if __name__ == '__main__':
    if (not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute()
            or not Path(sys.argv[1]).is_file() or not os.access(sys.argv[1], os.X_OK)):
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Guarded(Path(sys.argv[1]), 'Review.test-1') as fixture:
        check(fixture)
    print('PASS: independent Guardian denial and named OpenAI scoped continuation (loopback only)')
