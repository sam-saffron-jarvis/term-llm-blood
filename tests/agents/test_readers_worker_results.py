#!/usr/bin/env python3
"""Executable workspace reader checks: bounded searches and refusing Responses workers."""

import json
from pathlib import Path
import sys

from readers_fixture import ReadersFixture, calls, last_user, pinned
from chatgpt_driver import GPT
from teams_fixture import result, tool_names
from test_readers_controls import (BOARD, QUESTION, READERS, DONE, chat, consent, finish,
                              single, team)


REFUSAL = 'private synthetic refusal'
FILE_DATA = 'synthetic read canary'


def run(binary, args, answer, install=None):
    solo = 'agents' not in args
    name = 'spawn_agent' if solo else 'swarm_run'
    receipts, workers = [], []

    def reply(body, index):
        pinned(body)
        if index == 0:
            assert last_user(body) == QUESTION
            return calls(('launch', name, args))
        if last_user(body) == QUESTION:
            receipt = json.loads(result(body, 'launch'))
            receipts.extend([receipt] if solo else receipt['members'])
            return DONE
        assert tool_names(body) == (READERS if solo else READERS | BOARD)
        workers.append(body)
        return answer(body)

    with ReadersFixture(binary, reply) as fx:
        root = fx.cwd / 'repo'
        root.mkdir()
        (root / 'proof.txt').write_text(FILE_DATA, encoding='utf-8')
        if install:
            install(root)
        with chat(fx) as (tty, _):
            consent(fx, tty, name, args, 1, readers=READERS)
            finish(tty)
        assert len(receipts) == (1 if solo else len(args['agents']))
        assert fx.posts == len(workers) + 2
        return receipts, workers


def search(binary):
    def install(root):
        (root / 'large.log').write_bytes(b'x' * (300 * 1024) + b'needle\n')
        (root / 'small.log').write_text('needle here\n', encoding='utf-8')
        (root / '.github').mkdir()
        (root / '.github/hidden.log').write_text('needle hidden\n', encoding='utf-8')

    def answer(body):
        if body['input'][-1].get('role') == 'user':
            return calls(('large', 'grep', dict(path='large.log', pattern='needle')),
                         ('mixed', 'grep', dict(include='*.log', pattern='needle')),
                         ('empty', 'grep', dict(path='small.log', pattern='missing')),
                         ('filtered', 'grep', dict(exclude='large.log', pattern='missing')))
        return 'Search checked.'

    rows, workers = run(binary, single('Search sample files'), answer, install)
    assert rows[0]['status'] == 'completed' and len(workers) == 2, rows
    body = workers[-1]
    for key in ('large', 'mixed'):
        value = result(body, key)
        assert 'incomplete' in value.lower() and '256 KiB' in value, value
        assert 'No matches found' not in value and 'needle hidden' not in value, value
    assert 'small.log:1:needle here' in result(body, 'mixed')
    for key in ('empty', 'filtered'):
        assert result(body, key) == 'No matches found.'


def refusal_events(kind, with_tools):
    parts = [dict(type='refusal', refusal=REFUSAL)]
    message = dict(type='message', role='assistant', content=parts)
    events = calls(('blocked', 'read_file', {'path': 'proof.txt'})) if with_tools else [dict(
        type='response.completed', response=dict(id='resp_refusal', status='completed', output=[]))]
    final = events[-1]['response']
    if kind == 'stream':
        events.insert(-1, dict(type='response.refusal.delta', delta=REFUSAL))
    elif kind == 'done':
        events.insert(-1, dict(type='response.refusal.done', refusal=REFUSAL))
    elif kind == 'item':
        events.insert(-1, dict(type='response.output_item.done', output_index=1, item=message))
    else:
        if kind == 'mixed':
            events.insert(-1, dict(type='response.output_text.delta', delta='tentative answer'))
        final['output'].append(message)
        if kind == 'json':
            return 200, final
    return events


def refusals(binary):
    cases = [('stream', False), ('stream', True), ('final', False), ('final', True),
             ('mixed', True), ('json', True), ('done', True), ('item', True)]
    prompts = {f'Worker {n}': case for n, case in enumerate(cases)}

    def answer(body):
        if body['input'][-1].get('role') != 'user':
            # A broken binary may have dispatched a call. Let it finish so
            # the test can report the actual counters and provider traffic.
            return 'Unexpected worker continuation.'
        return refusal_events(*prompts[last_user(body)])

    for args in [single(prompt) for prompt in prompts] + [team(*prompts)]:
        rows, workers = run(binary, args, answer)
        assert len(workers) == len(rows), ('unexpected worker replay', rows)
        assert FILE_DATA not in json.dumps(workers)
        for row in rows:
            assert row['status'] == 'failed' and row['error'] == 'provider refused', row
            assert not row['output'] and REFUSAL not in json.dumps(row), row
            if 'agent_id' in row:
                assert (row['read_ok'], row['read_error']) == (0, 0), row


def public_ask():
    # Public ask retains its visible refusal behavior on the same transport.
    for kind in ('stream', 'final'):
        with GPT() as fixture:
            fixture.turns = [refusal_events(kind, False)]
            reply = fixture.run('ask', 'Public refusal check')
            assert reply.returncode == 0 and reply.stdout.decode().strip() == REFUSAL, reply
            assert len(fixture.requests) == 1


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_readers_worker_results.py /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    search(binary)
    refusals(binary)
    public_ask()
    print('OK: scoped grep reports incomplete scans; refusing workers fail before tool dispatch')
