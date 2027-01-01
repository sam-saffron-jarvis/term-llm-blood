#!/usr/bin/env python3
"""Pinned Go ordinary child slots and terminal-chat generation wakes."""

import json
from threading import Event

from ask_driver import Ask, tool
from chat_driver import Chat


def results(messages):
    return {m['tool_call_id']: m['content'] for m in messages if m['role'] == 'tool'}


def call(call_id, name, **args):
    return [tool(call_id, name, json.dumps(args))]


class ChatWakes:
    host = None
    release_first = Event()
    release_second = Event()

    def __len__(self):
        return 15

    def __getitem__(self, i):
        messages = self.host.requests[i]['messages']
        user = [m['content'] for m in messages if m['role'] == 'user']
        if 'First child task.' in user[0]:
            assert self.release_first.wait(8)
            return ['SENSITIVE CHILD OUTPUT']
        if 'Second child task.' in user[0]:
            assert self.release_second.wait(8)
            return ['Second child finished.']
        if 'trusted host lifecycle notice' in user[-1]:
            notice = user[-1]
            assert 'SENSITIVE CHILD OUTPUT' not in notice
            if 'Satisfied wait_agent watches' in notice:
                assert 'the first watch' in notice and 'other children may still be running' in notice
                self.release_second.set()
                return ['Watch woke the parent.']
            assert 'All subagents for this session have finished.' in notice
            assert self.first_id not in notice and self.second_id in notice
            return ['Barrier woke the parent.']
        tool_results = results(messages)
        if 'first' not in tool_results:
            return call('first', 'spawn_agent', agent_name='developer', prompt='First child task.', wait=0)
        first = json.loads(tool_results['first'])
        self.first_id = first['agent_id']
        assert first['wake_policy'] == 'lifecycle'
        if 'second' not in tool_results:
            return call('second', 'spawn_agent', agent_name='developer', prompt='Second child task.',
                        wait=0, notify_when_done=True)
        second = json.loads(tool_results['second'])
        self.second_id = second['agent_id']
        assert second['wake_policy'] == 'eager'
        if 'watch' not in tool_results:
            return call('watch', 'wait_agent', agent_ids=[first['handle']], mode='watch',
                        return_when='any', note='the first watch')
        watch = json.loads(tool_results['watch'])[0]
        assert watch['watch_status'] == 'pending' and watch['status_only'] and 'output' not in watch
        self.release_first.set()
        return ['Waiting for host wake.']


wake = ChatWakes()
with Chat(args=('@developer', '--yolo', '--session-db=child-wake.db'), turns=wake, gap=0) as chat:
    wake.host = chat
    chat.send('Delegate two fixture tasks.\r')
    chat.expect('Barrier woke the parent.', timeout=15)
    chat.expect_idle()
    offered = [m['content'] for req in chat.requests for m in req['messages'][-1:]
               if 'trusted host lifecycle notice' in m.get('content', '')]
    assert len(offered) == 2, offered
    assert sum(wake.first_id in notice for notice in offered) == 1
    assert sum(wake.second_id in notice for notice in offered) == 1


class AskQueue:
    host = None
    release = Event()

    def __len__(self):
        return 25

    def __getitem__(self, i):
        messages = self.host.requests[i]['messages']
        user = next(m['content'] for m in messages if m['role'] == 'user')
        if 'Child slot ' in user:
            assert self.release.wait(8)
            return ['A child finished.']
        tool_results = results(messages)
        for index in range(7):
            key = f'child{index}'
            if key not in tool_results:
                return call(key, 'spawn_agent', agent_name='developer', prompt=f'Child slot {index}.', wait=0)
        fifth = json.loads(tool_results['child5'])
        sixth = json.loads(tool_results['child6'])
        assert fifth['status'] == sixth['status'] == 'queued'
        if 'listing' not in tool_results:
            return call('listing', 'list_agents', status='queued')
        queued = json.loads(tool_results['listing'])
        assert {r['agent_id'] for r in queued} == {fifth['agent_id'], sixth['agent_id']}
        if 'cancel' not in tool_results:
            return call('cancel', 'cancel_agent', agent_id=sixth['handle'])
        assert json.loads(tool_results['cancel'])['status'] == 'cancelled'
        self.release.set()
        if 'result' not in tool_results:
            return call('result', 'wait_agent', agent_ids=[fifth['handle']], max_wait=8)
        completed = json.loads(tool_results['result'])[0]
        assert completed['duration_ms'] > 0 and completed['status'] == 'completed' and completed['resumable']
        return ['Queued cancellation verified.']


queue = AskQueue()
with Ask(args=('@developer', '--yolo'), turns=queue, gap=0) as ask:
    queue.host = ask
    assert ask.finish(20) == 0 and 'Queued cancellation verified.' in ask.text, (ask.text, ask.stderr)
    child_prompts = [m['content'] for req in ask.requests for m in req['messages']
                     if m['role'] == 'user' and 'Child slot ' in m['content']]
    assert sum('Child slot 5.' in p for p in child_prompts) == 1
    assert not any('Child slot 6.' in p for p in child_prompts)

print('OK: watches and barriers wake once; queued launches and cancellation preserve slot ownership')


class PendingRestart:
    host = None
    close_provider = Event()

    def __len__(self):
        return 8

    def __getitem__(self, i):
        messages = self.host.requests[i]['messages']
        user = next(m['content'] for m in messages if m['role'] == 'user')
        if 'Interrupted fixture child.' in user:
            assert self.close_provider.wait(10)
            return ['This result cannot be delivered by the stopped host.']
        tool_results = results(messages)
        if 'child' not in tool_results:
            return call('child', 'spawn_agent', agent_name='developer', prompt='Interrupted fixture child.', wait=0)
        if 'watch' not in tool_results:
            launch = json.loads(tool_results['child'])
            return call('watch', 'wait_agent', agent_ids=[launch['agent_id']], mode='watch', note='persist this watch')
        assert json.loads(tool_results['watch'])[0]['watch_status'] == 'pending'
        return ['Pending across restart.']


restart = PendingRestart()
with Chat(args=('@developer', '--yolo', '--session-db=restart.db'), turns=restart, gap=0) as chat:
    restart.host = chat
    chat.send('Start work and leave before it finishes.\r')
    chat.expect('Pending across restart.')
    chat.expect_idle()
    assert chat.quit() == 0
    restart.close_provider.set()
    # Restart against the original database, including its private mode and
    # any companion state. A byte-only copy depends on the runner's umask.
    resume_args = (f'--session-db={chat.root / "restart.db"}', '--resume=#1', '--tools=wait_agent,list_agents')
    with Chat(args=resume_args, turns=[['Recovered the pending watch.']], gap=0) as resumed:
        resumed.expect('Recovered the pending watch.')
        resumed.expect_idle()
        [request] = resumed.requests
        notice = request['messages'][-1]['content']
        assert 'persist this watch' in notice and 'host_restarted' in notice, notice
        assert {t['function']['name'] for t in request['tools']} == {'wait_agent', 'list_agents'}
        assert resumed.quit() == 0

    with Chat(args=resume_args, turns=[], gap=0) as settled:
        settled.read(1)
        assert settled.quit() == 0 and not settled.requests, settled.requests

print('OK: restart delivers one persisted pending watch without granting or repeating a launch')


class DelegatedWake:
    host = None

    def __len__(self):
        return 9

    def __getitem__(self, i):
        messages = self.host.requests[i]['messages']
        users = [m['content'] for m in messages if m['role'] == 'user']
        tool_results = results(messages)
        if 'Grandchild fixture.' in users[0]:
            return ['Grandchild complete.']
        if 'Delegated child fixture.' in users[0]:
            if 'grandchild' not in tool_results:
                return call('grandchild', 'spawn_agent', agent_name='developer', prompt='Grandchild fixture.', wait=0)
            grand = json.loads(tool_results['grandchild'])
            assert grand.get("agent_id"), grand

            if 'trusted host lifecycle notice' not in users[-1]:
                return ['Delegated child initially done.']
            assert grand['agent_id'] in users[-1]
            return ['Delegated child received its wake.']
        if 'delegate' not in tool_results:
            return call('delegate', 'spawn_agent', agent_name='fixture-nested', prompt='Delegated child fixture.', wait=8)
        child = json.loads(tool_results['delegate'])
        assert child['output'] == 'Delegated child received its wake.' and child['status'] == 'completed', child
        return ['Top-level ask finished without a wake.']


delegated = DelegatedWake()
profiles = {
    '.config/term-llm/agents/fixture-parent/agent.yaml': (
        'name: fixture-parent\ntools: {enabled: [spawn_agent]}\n'
        'spawn: {allowed_agents: [fixture-nested], max_depth: 2}\n'),
    '.config/term-llm/agents/fixture-nested/agent.yaml': (
        'name: fixture-nested\ntools: {enabled: [spawn_agent, wait_agent]}\n'
        'spawn: {allowed_agents: [developer]}\n'),
}
with Ask(args=('@fixture-parent', '--yolo'), files=profiles, turns=delegated, gap=0) as ask:
    delegated.host = ask
    assert ask.finish(14) == 0 and 'Top-level ask finished without a wake.' in ask.text, (ask.text, ask.stderr)
    assert len(ask.requests) == 6

print('OK: delegated asks continue with their own descendants’ completion notice')
