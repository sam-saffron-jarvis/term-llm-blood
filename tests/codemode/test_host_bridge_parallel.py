#!/usr/bin/env python3
"""Host calls in one cell can settle out of order without replay or leaked effects."""

import json
import time
from threading import Event

from ask_driver import Ask, tool
from cell_fixture import CellTurns, cell_receipt
from chat_driver import Chat


PARALLEL = r'''
const calls = [
  tools.shell({command: 'while [ ! -f ready ]; do sleep .05; done; sleep .25; printf first', timeout_seconds: 3}),
  tools.shell({command: 'touch ready; printf second'}),
];
const order = [];
for await (const settled of settleInOrder(calls)) order.push(settled.index);
const results = await Promise.all(calls);
return JSON.stringify([order, results[0].text.includes('first'), results[1].text.includes('second')]);
'''


def check_parallel():
    call = {'code': PARALLEL}
    args = ('--tools', 'spawn_script,shell', '--yolo')
    with Ask(args=args, turns=[[tool('parallel', 'spawn_script', json.dumps(call))], ['ask done']], gap=0) as s:
        assert s.finish() == 0, s.text
        receipt = cell_receipt(s.requests[1]['messages'][-1]['content'])
        assert receipt['status'] == 'completed' and json.loads(receipt['output']) == [[1, 0], True, True], receipt
        calls = receipt['calls']
        assert len(calls) == 2 and len({call['call_id'] for call in calls}) == 2, calls
    with Chat(args=args, turns=[{'calls': [('parallel', 'spawn_script', call)]}, ['chat done']], gap=0) as s:
        s.send('Exercise the two concurrent calls\r')
        s.expect('chat done', timeout=10)
        receipt = cell_receipt(s.requests[1]['messages'][-1]['content'])
        assert receipt['status'] == 'completed' and json.loads(receipt['output']) == [[1, 0], True, True], receipt
        assert s.quit() == 0, s.text


def check_cancel():
    code = r'''
    const calls = ['one', 'two'].map(x => tools.shell({command: `touch ${x}.started; sleep 3; touch ${x}.late`}));
    await tools.shell({command: 'while [ ! -f one.started ] || [ ! -f two.started ]; do sleep .05; done', timeout_seconds: 2});
    text('both started');
    await Promise.all(calls);
    store('must_not_commit', true);
    '''
    turns = CellTurns([
        {'calls': [('pending', 'spawn_script', {'code': code, 'max_wait': 2})]},
        {'calls': [('cancel', 'cancel_script', {'cell_from': 'pending'})]},
        {'calls': [('check', 'spawn_script', {'code': "await tools.shell({command: 'sleep 3'}); return load('must_not_commit') ?? 'absent'"})]},
        ['cancel checked'],
    ])
    with Chat(args=('--tools', 'spawn_script,shell', '--yolo'), turns=turns, gap=0) as s:
        turns.run = s
        s.send('Cancel two running calls\r')
        s.expect('cancel checked', timeout=12)
        initial, cancelled, check = [cell_receipt(r['messages'][-1]['content']) for r in s.requests[1:4]]
        assert initial['output'] == 'both started', initial
        assert cancelled['status'] == 'cancelled' and not cancelled['state_committed'], cancelled
        assert len(cancelled['unsettled_calls']) == 2, cancelled
        assert check['status'] == 'completed' and check['output'] == 'absent', check
        assert all((s.root / f'{name}.started').exists() and not (s.root / f'{name}.late').exists()
                   for name in ('one', 'two')), list(s.root.iterdir())
        assert s.quit() == 0, s.text


def check_deadline():
    code = r'''
    await Promise.all(['one', 'two'].map(x => tools.shell({command: `touch ${x}.started; sleep 3; touch ${x}.late`})));
    '''
    with Ask(args=('--tools', 'spawn_script,shell', '--yolo', '--timeout=1500ms'),
             turns=[[tool('deadline', 'spawn_script', json.dumps({'code': code}))]], gap=0) as s:
        assert s.finish(8) != 0 and b"deadline exceeded" in s.stderr, (s.text, s.stderr)
        assert all((s.root / f'{name}.started').exists() for name in ('one', 'two')), list(s.root.iterdir())
        time.sleep(3)
        assert all(not (s.root / f'{name}.late').exists() for name in ('one', 'two')), list(s.root.iterdir())


def check_approval():
    code = r'''
    const results = await Promise.all([
      tools.shell({command: 'touch denied-marker'}),
      tools.shell({command: 'touch allowed-marker'}),
    ]);
    return JSON.stringify(results.map(r => r.isError));
    '''
    with Ask(args=('--tools', 'spawn_script,shell', '--approval', 'prompt'),
             turns=[[tool('prompt', 'spawn_script', json.dumps({'code': code}))], ['approval done']],
             tty=True, gap=0) as s:
        s.expect('Allow shell?')
        assert 'allowed-marker' not in s.text, s.text
        assert not (s.root / 'denied-marker').exists() and not (s.root / 'allowed-marker').exists()
        s.send('n')
        s.expect('allowed-marker')
        assert not (s.root / 'allowed-marker').exists()
        s.send('y')
        assert s.finish() == 0, s.text
        receipt = cell_receipt(s.requests[1]['messages'][-1]['content'])
        assert receipt['status'] == 'completed' and json.loads(receipt['output']) == [True, False], receipt
        assert not (s.root / 'denied-marker').exists() and (s.root / 'allowed-marker').exists()


class ParallelChildren:
    host = None

    def __init__(self, chat):
        self.chat = chat
        self.second_started = Event()
        self.started = []

    def __len__(self):
        return 10

    def __getitem__(self, i):
        messages = self.host.requests[i]['messages']
        user = next(m['content'] for m in messages if m['role'] == 'user')
        if 'Fixture child one' in user:
            self.started.append('one')
            # The first generation cannot finish until the second is admitted.
            self.second_started.wait(5)
            return ['first reply']
        if 'Fixture child two' in user:
            self.started.append('two')
            self.second_started.set()
            return ['second reply']
        if i == 0:
            args = {'code': r'''
const first = JSON.parse((await tools.spawn_agent({agent_name:'developer', prompt:'Fixture child one', wait:0})).text);
const [waited, second] = await Promise.all([
  tools.wait_agent({agent_ids:[first.agent_id], max_wait:3}),
  tools.spawn_agent({agent_name:'developer', prompt:'Fixture child two', wait:3}),
]);
return JSON.stringify([JSON.parse(waited.text)[0].output, JSON.parse(second.text).output]);
'''}
            if self.chat:
                return {'calls': [('children', 'spawn_script', args)]}
            return [tool('children', 'spawn_script', json.dumps(args))]
        return ['child overlap checked']


def check_children():
    for chat in (False, True):
        turns = ParallelChildren(chat)
        driver = Chat if chat else Ask
        with driver(args=('@developer', '--yolo'), turns=turns, gap=0) as s:
            turns.host = s
            if chat:
                s.send('Wait for children concurrently\r')
                s.expect('child overlap checked', timeout=10)
            else:
                assert s.finish(12) == 0, (s.text, s.stderr)
            receipt, = [cell_receipt(m['content']) for req in s.requests for m in req['messages'][-1:]
                        if m.get('tool_call_id') == 'children']
            assert turns.started.count('one') == turns.started.count('two') == 1, turns.started
            assert receipt['status'] == 'completed' and json.loads(receipt['output']) == ['first reply', 'second reply'], receipt
            if chat:
                assert s.quit() == 0, s.text


if __name__ == '__main__':
    check_parallel()
    check_cancel()
    check_deadline()
    check_approval()
    check_children()
