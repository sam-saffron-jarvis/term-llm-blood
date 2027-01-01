#!/usr/bin/env python3
"""A separate Guardian verdict cannot rebind or authorize scoped Grok."""

import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from opencode_fixture import resp
from test_model_switch_guardian import Chat, START, VERDICT, sse
from test_grok_effort_shared import (CATALOG, DECOY, DISCOVERY, HIGH, MODEL, NEARBY,
                             RESPONSES, Shared, tool_events)


class Guarded(Shared):
    def _handler(self):
        fx = self
        fx.reviews = []

        class Peer(super()._handler()):
            def do_POST(self):
                if self.path != '/inactive/chat/completions':
                    return super().do_POST()
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1048576:
                    return self.deny()
                body = json.loads(self.rfile.read(size))
                headers = self.record(fx.reviews, body)
                if (headers.get('authorization') != ['Bearer ' + DECOY] or
                        any(k.startswith('x-grok-') for k in headers) or
                        len(fx.reviews) != 1 or len(fx.trace) != 3):
                    return self.deny()
                self.reply(200, sse({'content': json.dumps(VERDICT)}), 'text/event-stream')

        return Peer


def check(fx):
    # The second profile is direct and independently authenticated, even
    # though it has the same configured model spelling as the foreground.
    with fx.config.open('a', encoding='utf-8') as out:
        out.write(f'guardian:\n  provider: {NEARBY}\n  model: {HIGH}\n  timeout_seconds: 4\n')
    target = fx.workspace / 'not-approved.txt'
    proposal = tool_events('write_file', {'path': target.name, 'content': 'denied'}, 'call_guarded')
    reply = 'No change made.'
    fx.replies.extend([proposal, resp(reply)])
    args = [str(fx.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file',
            '--approval', 'auto', '-p', 'grok:' + HIGH]
    with Chat(args, fx.env, fx.workspace) as tty:
        tty.expect('Type a message', idle_model=HIGH, timeout=5)
        tty.send('Check the write denial in this fixture.')
        tty.expect(reply, idle_model=HIGH, timeout=7)
        tty.quit()
        fx.no_secrets(bytes(tty.output))
    assert not target.exists() and not fx.replies
    rows = fx.drain()
    assert [(method, path) for method, path, _, _ in rows] == [
        ('GET', DISCOVERY), ('GET', CATALOG), ('POST', RESPONSES), ('POST', RESPONSES)]
    initial, resumed = [row[3] for row in rows[2:]]
    for body in (initial, resumed):
        assert body['model'] == MODEL and body['reasoning'] == {'effort': 'high', 'summary': 'auto'}
        assert START not in json.dumps(body)
    assert initial['prompt_cache_key'] and initial['prompt_cache_key'] == resumed['prompt_cache_key']
    (_, _, _, review), = fx.reviews
    assert review['model'] == MODEL and review['reasoning_effort'] == 'high'
    assert START in json.dumps(review['messages'])
    assert not review.get('tools') and 'prompt_cache_key' not in review
    fx.no_secrets(json.dumps(review))
    receipt, = [row for row in resumed['input'] if row.get('type') == 'function_call_output']
    assert receipt['call_id'] == 'call_guarded' and 'Error [PERMISSION_DENIED]: guardian denied this action:' in receipt['output']


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with Guarded(Path(sys.argv[1])) as fixture:
        check(fixture)
    print('PASS: separate Guardian denial retains scoped Grok base, effort and continuation')
