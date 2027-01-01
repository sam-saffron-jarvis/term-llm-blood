#!/usr/bin/env python3
"""Managed children resume saved tool history under the same parent scope."""

import json
from threading import Event

from ask_driver import Ask, tool
from chat_driver import Chat


def authored(text):
    # Pinned Go Chat Completions folds request-only developer guidance
    # into the active user message. Strip only that complete envelope.
    if text.startswith('<developer>\n'):
        guidance, separator, prompt = text.partition('</developer>\n\n')
        assert separator and '<update_plan_guidance>' in guidance, text
        return prompt
    return text


class Turns:
    """Reply after reading the generated child ID, without guessing it."""

    host = None

    def __len__(self):
        return 10

    def __getitem__(self, i):
        if i == 0:
            return self.call('spawn', 'spawn_agent', agent_name='developer',
                             prompt='Inspect the fixture file.', wait=8)
        messages = self.host.requests[i]['messages']
        results = {m['tool_call_id']: m['content'] for m in messages if m['role'] == 'tool'}
        if i == 1:
            return self.call('read', 'read_file', path='marker.txt')
        if i == 2:
            assert 'child-specific marker' in results['read'], results
            return ['Original child answer.']
        if i == 7:
            assert 'child-specific marker' in results['read'], results
            assert any(m.get('content') == 'Original child answer.' for m in messages), messages[-5:]
            assert authored(messages[-1]['content']) == 'Follow up on the marker.', messages[-1]
            return ['Follow-up child answer.']
        first = json.loads(results['spawn'])
        assert first['status'] == 'completed' and first['resumable'], first
        assert first['output'] == 'Original child answer.', first
        assert 'configured_model' not in first, first
        if i == 3:
            return self.call('denied', 'continue_agent', agent_id='outside-parent-scope', wait=0,
                             instructions='This request must not start a child.')
        assert 'agent not found for this parent session' in results['denied'], results
        if i == 4:
            return self.call('watch', 'wait_agent', agent_ids=[first['handle']], mode='watch')
        if isinstance(self.host, Ask):
            assert 'wait_agent watch mode' in results['watch'], results
        else:
            # Go agentwake.Register retires a watch whose only target was
            # already collected by the inline spawn call.
            [watched] = json.loads(results['watch'])
            assert watched['watch_status'] == 'settled' and watched['status_only'] and 'output' not in watched
        if i == 5:
            return self.call('peek', 'wait_agent', agent_ids=[first['handle']], mode='peek')
        peek = json.loads(results['peek'])[0]
        assert peek['status_only'] and not peek.get('output'), peek
        if i == 6:
            return self.call('resume', 'continue_agent', agent_id=first['handle'], wait=8,
                             instructions='Follow up on the marker.', label='Follow-up')
        resumed = json.loads(results['resume'])
        assert resumed['agent_id'] == first['agent_id'] and resumed['handle'] == first['handle'], resumed
        assert resumed['run_generation'] == 2 and resumed['label'] == 'Follow-up', resumed
        assert resumed['output'] == 'Follow-up child answer.' and resumed['resumable'], resumed
        assert resumed['turns_used'] == 3, resumed
        if i == 8:
            return self.call('list', 'list_agents', status='completed')
        rows = json.loads(results['list'])
        assert len(rows) == 1, rows
        assert rows[0]['stop_reason'] == 'completed' and rows[0]['collected'], rows
        return ['Lifecycle verified.']

    @staticmethod
    def call(call_id, name, **args):
        return [tool(call_id, name, json.dumps(args))]


files = {'marker.txt': 'child-specific marker\n'}
for host in ('ask', 'chat'):
    turns = Turns()
    if host == 'ask':
        with Ask(args=('@developer', '--yolo'), turns=turns, files=files, gap=0) as ask:
            turns.host = ask
            assert ask.finish(22) == 0 and 'Lifecycle verified.' in ask.text, (ask.text, ask.stderr)
            assert len(ask.requests) == 10
    else:
        with Chat(args=('@developer', '--yolo', '--session-db=child-fixture.db'), turns=turns, files=files, gap=0) as chat:
            turns.host = chat
            chat.send('Run child lifecycle test.\r')
            chat.expect('Lifecycle verified.', timeout=22)
            chat.expect_idle()
            assert len(chat.requests) == 10

class Steering:
    host = None
    entered = Event()

    def __len__(self):
        return 8

    def __getitem__(self, i):
        request = self.host.requests[i]
        messages = request['messages']
        user = [authored(m['content']) for m in messages if m['role'] == 'user']
        results = {m['tool_call_id']: m['content'] for m in messages if m['role'] == 'tool'}
        if user[0] == 'Steering target.':
            if len(user) == 1:
                self.entered.set()
                # Keep this generation active while the parent steers it.
                return ['before '] * 25
            assert user[-1] == 'Change course.', user
            return ['Acknowledged correction.']
        call = Turns.call
        if 'launch' not in results:
            return call('launch', 'spawn_agent', agent_name='developer', label='Initial',
                        prompt='Steering target.', wait=0)
        launch = json.loads(results['launch'])
        assert launch['status'] in ('queued', 'running'), launch
        ref = launch['handle']
        if 'steer' not in results:
            assert self.entered.wait(4)
            return call('steer', 'continue_agent', agent_id=ref,
                        instructions='Change course.', label='Corrected')
        steering = json.loads(results['steer'])
        assert steering['intervention_disposition'] == 'queued' and steering['steering_id'], steering
        assert steering['label'] == 'Initial' and steering['pending_label'] == 'Corrected', steering
        if 'collect' not in results:
            return call('collect', 'wait_agent', agent_ids=[ref], max_wait=8)
        collected = json.loads(results['collect'])[0]
        assert collected['status'] == 'completed' and collected['label'] == 'Corrected', collected
        assert collected['run_generation'] == 1 and 'Acknowledged correction.' in collected['output'], collected
        return ['Steering verified.']


steering = Steering()
with Ask(args=('@developer', '--yolo'), turns=steering, gap=.08) as ask:
    steering.host = ask
    assert ask.finish(18) == 0 and 'Steering verified.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == 6

print('OK: ask/chat resume same-child history and running steering commits label only after delivery')
