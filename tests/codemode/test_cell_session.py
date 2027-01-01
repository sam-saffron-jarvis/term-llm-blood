#!/usr/bin/env python3
"""Exercise independent code cells through real ask and chat provider requests."""

import json
import subprocess
import threading

from ask_driver import Ask, tool
from cell_fixture import cell_receipt
from chat_driver import Chat


def observations(body):
    out = {}
    for message in body['messages']:
        if message['role'] != 'tool':
            continue
        out[message['tool_call_id']] = cell_receipt(message['content'])
    return out


def workers_of(parent):
    procs = subprocess.check_output(['ps', '-ax', '-o', 'pid=', '-o', 'ppid='], text=True)
    return {int(pid) for pid, owner in map(str.split, procs.splitlines()) if owner == str(parent)}


def assert_workers_gone(workers):
    assert workers, 'expected a live sandbox worker before exit'
    remaining = subprocess.check_output(['ps', '-ax', '-o', 'pid='], text=True)
    assert not (workers & {int(pid) for pid in remaining.split()}), workers


def ask_call(call_id, name, **args):
    return [tool(call_id, name, json.dumps(args))]


class AskRounds:
    def __init__(self):
        self.ready = threading.Event()
        self.host = None
        self.ids = []
        self.workers = set()

    def __len__(self):
        return 17

    def __getitem__(self, index):
        assert self.ready.wait(3)
        if index < 8:
            return ask_call(f'start{index}', 'spawn_script', max_wait=0, code=(
                f"store('unsafe{index}',true); for (let i=0;i<12;i++) await sleep(900); return 'late'"))
        if index == 8:
            for i in range(8):
                receipt = observations(self.host.requests[i+1])[f'start{i}']
                assert receipt['status'] == 'running', receipt
                self.ids.append(receipt['cell_id'])
            assert len(set(self.ids)) == 8 and all(self.ids), self.ids
            return ask_call('full', 'spawn_script', code="store('ninth',true); return 'must not run'")
        if index == 9:
            full = observations(self.host.requests[index])['full']
            assert full['status'] == 'busy' and full['error_code'] == 'session_cell_limit', full
            assert set(full['live_cell_ids']) == set(self.ids), full
            return ask_call('poll', 'wait_script', cell_id=self.ids[0], max_wait=0)
        if index == 10:
            assert observations(self.host.requests[index])['poll']['status'] == 'running'
            return ask_call('yield', 'wait_script', cell_id=self.ids[0], max_wait=1)
        if index == 11:
            assert observations(self.host.requests[index])['yield']['status'] == 'yielded'
            return [tool(f'cancel{i}', 'cancel_script', json.dumps({'cell_id': cell}), index=i)
                    for i, cell in enumerate(self.ids)]
        if index == 12:
            done = observations(self.host.requests[index])
            assert all(done[f'cancel{i}']['status'] == 'cancelled' for i in range(8)), done
            return ask_call('unknown', 'wait_script', cell_id='no-such-handle', max_wait=0)
        if index == 13:
            unknown = observations(self.host.requests[index])['unknown']
            assert unknown['status'] == 'unknown' and unknown['error_code'] == 'unknown_cell', unknown
            return ask_call('verify', 'spawn_script', code=(
                "return Array.from({length:8},(_,i)=>load('unsafe'+i)).every(x=>x===undefined) && load('ninth')===undefined"))
        if index == 14:
            checked = observations(self.host.requests[index])['verify']
            assert checked['status'] == 'completed' and checked['output'] == 'true', checked
            return [tool(f'recent{i}', 'wait_script', json.dumps({'cell_id': cell, 'max_wait': 0}), index=i)
                    for i, cell in enumerate(self.ids)]
        if index == 15:
            done = observations(self.host.requests[index])
            statuses = [done[f'recent{i}']['status'] for i in range(8)]
            assert statuses.count('cancelled') == 7 and statuses.count('unknown') == 1, statuses
            return ask_call('exit-live', 'spawn_script', max_wait=0, code=(
                "for(let i=0;i<12;i++) await sleep(900); return 'unexpected finish'"))
        running = observations(self.host.requests[index])['exit-live']
        assert running['status'] == 'running', running
        self.workers = workers_of(self.host.pid)
        return ['All cell observations checked.']


def check_ask():
    rounds = AskRounds()
    with Ask(args=('--tools', 'spawn_script', '--yolo'), turns=rounds, gap=0, start=0) as ask:
        rounds.host = ask
        rounds.ready.set()
        assert ask.finish(timeout=14) == 0 and 'All cell observations checked.' in ask.text, (ask.text, ask.stderr)
        assert_workers_gone(rounds.workers)


def check_chat():
    turns = [
        {'calls': [('start', 'spawn_script', {'code': "await sleep(900); return 'persisted'", 'max_wait': 0})]},
        ['The first user turn is finished.'],
    ]
    with Chat(args=('--tools', 'spawn_script'), turns=turns, gap=0, start=0) as chat:
        chat.send('Start a script without waiting.\r')
        chat.expect('The first user turn is finished.')
        chat.expect_idle()
        cell = observations(chat.requests[1])['start']
        assert cell['status'] == 'running', cell
        # The previous user turn ended before the script, but did not cancel
        # it. The next request projects the current roster before the prompt.
        turns.extend([
            {'calls': [('collect', 'wait_script', {'cell_id': cell['cell_id'], 'max_wait': 3})]},
            ['The second user turn is finished.'],
        ])
        chat.send('Collect the previous script.\r')
        chat.expect('The second user turn is finished.')
        chat.expect_idle()
        notice = json.dumps(chat.requests[2]['messages'])
        assert '<live_code_cells>' in notice and cell['cell_id'] in notice, notice
        assert '<live_code_cells>' not in json.dumps(chat.requests[1]['messages'])
        got = observations(chat.requests[3])['collect']
        assert got['status'] == 'completed' and got['output'] == 'persisted', got
        assert chat.quit() == 0, chat.text


def check_chat_stop():
    long_code = "store('staged',true); for(let i=0;i<12;i++) await sleep(900); return 'not cancelled'"
    turns = [
        {'calls': [('first', 'spawn_script', {'code': long_code, 'max_wait': 0}),
                   ('second', 'spawn_script', {'code': long_code, 'max_wait': 0})]},
        ['Two cells are still running.'],
    ]
    with Chat(args=('--tools', 'spawn_script'), turns=turns, gap=0, start=0) as chat:
        chat.send('Start two cells.\r')
        chat.expect('Two cells are still running.')
        chat.expect_idle()
        started = observations(chat.requests[1])
        ids = [started[label]['cell_id'] for label in ('first', 'second')]
        turns.append({'calls': [('wait', 'wait_script', {'cell_id': ids[0], 'max_wait': 7})]})
        chat.send('Wait for the first cell.\r')
        chat.expect('wait_script')
        chat.send('\x1b')
        chat.expect('Cancelled', timeout=4)
        chat.expect_idle()
        turns.extend([
            {'calls': [('one', 'wait_script', {'cell_id': ids[0], 'max_wait': 0}),
                       ('two', 'wait_script', {'cell_id': ids[1], 'max_wait': 0})]},
            {'calls': [('check', 'spawn_script', {'code': "return load('staged') === undefined"})]},
            {'calls': [('exit-live', 'spawn_script', {'code': long_code, 'max_wait': 0})]},
            ['Stopped and ready to exit.'],
        ])
        chat.send('Check both stopped cells.\r')
        chat.expect('Stopped and ready to exit.')
        chat.expect_idle()
        cancelled = observations(chat.requests[4])
        assert cancelled['one']['status'] == cancelled['two']['status'] == 'cancelled', cancelled
        checked = observations(chat.requests[5])['check']
        assert checked['status'] == 'completed' and checked['output'] == 'true', checked
        assert observations(chat.requests[6])['exit-live']['status'] == 'running'
        # The Blood worker is a separate OS process. Verify its PID is gone
        # once chat returns, rather than waiting for its wall timer to expire.
        workers = workers_of(chat.pid)
        assert chat.quit() == 0, chat.text
        assert_workers_gone(workers)


check_ask()
check_chat()
check_chat_stop()
print('OK: live limit, polling and yields, cancel, unknown handles, cross-turn chat, Stop, and exit')
