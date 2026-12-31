#!/usr/bin/env python3
"""Cross-process board exchange and last-turn side-effect guard, loopback only."""

import json
import sys
import threading

from n06_swarm_fixture import MODEL, SwarmFixture

WRITER = 'fixture writer prompt'
READER = 'fixture reader prompt'
NONCE = 'board-only-marker-76e1'


def tool(name, call_id, args):
    item = dict(type='function_call', id='item_' + call_id, call_id=call_id,
                name=name, arguments=json.dumps(args), status='completed')
    return [dict(type='response.output_item.done', output_index=0, item=item),
            dict(type='response.completed', response=dict(
                id='resp_' + call_id, status='completed', output=[item]))]


def run_case(binary, extra, writer_can_post):
    reader_first = threading.Event()
    # In the successful case hold the reader's first response until both real
    # POST handlers are active. The short cap-case read need not wait for a post.
    writer_first = threading.Event()

    def reply(body, _index):
        items = body['input']
        text = json.dumps(items)
        assert (WRITER in text) != (READER in text), items
        assert {item['name'] for item in body['tools']} == {'board_read', 'board_post'}
        results = [item for item in items if item.get('type') == 'function_call_output']
        if not results:
            assert NONCE not in text
            if WRITER in text:
                writer_first.set()
                assert reader_first.wait(4), 'reader never reached its first POST'
                return tool('board_post', 'call_post', {'message': NONCE})
            reader_first.set()
            assert writer_first.wait(4), 'writer never reached its first POST'
            return tool('board_read', 'call_read', {
                'after': 1, 'wait_ms': 4000 if writer_can_post else 350,
            })
        assert len(results) == 1, results
        call, outcome = items[-2:]
        assert call['type'] == 'function_call' and call['call_id'] == outcome['call_id']
        output = json.loads(outcome['output'])
        if WRITER in text:
            assert writer_can_post, 'capped worker made a continuation POST'
            assert call['name'] == 'board_post' and call['call_id'] == 'call_post'
            assert output == {'id': 2}, output
            return 'writer completed'
        assert call['name'] == 'board_read' and call['call_id'] == 'call_read'
        posts = [{'id': 2, 'from': 'w01', 'message': NONCE}] if writer_can_post else []
        assert output == {'posts': posts, 'more': False}, output
        return 'reader completed'

    with SwarmFixture(binary, reply) as fx:
        for name, turns in [('fixture-writer', 1), ('fixture-reader', 2)]:
            profile = fx.config.parent / 'agents' / name / 'agent.yaml'
            profile.parent.mkdir(parents=True)
            profile.write_text(f'max_turns: {turns}\n', encoding='utf-8')
        roster = fx.cwd / 'board.js'
        roster.write_text('export default ' + json.dumps({'agents': [
            {'agent': 'fixture-writer', 'prompt': WRITER},
            {'agent': 'fixture-reader', 'prompt': READER},
        ]}) + ';\n', encoding='utf-8')
        proc = fx.run('swarm', '--json', '--concurrency=2', *extra, roster.name)
        assert proc.returncode == (0 if writer_can_post else 1), (proc.stdout, proc.stderr)
        assert proc.stderr == (b'' if writer_can_post else b'swarm: 1 of 2 members failed\n')
        rows = sorted(map(json.loads, proc.stdout.splitlines()), key=lambda row: row['id'])
        assert rows == [
            dict(id='w01', agent='fixture-writer', provider='chatgpt', model=MODEL,
                 **({'output': 'writer completed'} if writer_can_post else
                    {'error': 'swarm max-turns exceeded'})),
            dict(id='w02', agent='fixture-reader', provider='chatgpt', model=MODEL,
                 output='reader completed'),
        ], rows
        assert (fx.gets, fx.posts) == (1, 4 if writer_can_post else 3)


if __name__ == '__main__':
    exe = sys.argv[1]
    run_case(exe, ('--max-turns=2',), True)
    run_case(exe, ('--max-turns=0',), False)
    print('OK: two independent workers shared a board message; a capped turn made no post or continuation')
