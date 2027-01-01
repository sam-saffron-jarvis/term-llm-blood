#!/usr/bin/env python3
"""Approve scoped single, continued, and concurrent team workers in a real chat PTY."""

import argparse
import json
from pathlib import Path
import threading

from readers_fixture import (ReadersFixture, Evidence, MODEL, READERS, WORKSPACE, approve, calls,
                        has_result, last_user, opt_in, pinned, replay)
from teams_fixture import tool_names
from profile_tools_fixture import SYSTEM


QUESTION = 'Use approved workspace workers for the observatory checks.'
ANSWER = 'The scoped workspace checks completed.'
SINGLE_PROMPT = 'Verify the solo workspace record.'
CONTINUE_PROMPT = 'Verify the follow-up workspace record.'
WRITER_PROMPT = 'Verify the east workspace record and share it.'
READER_PROMPT = 'Verify the west workspace record and reply to the east worker.'
BOARD = {'board_read', 'board_post'}
SPAWN = ('single-launch', 'spawn_agent', dict(agent_name='developer', prompt=SINGLE_PROMPT,
                                             cwd=WORKSPACE, wait=15))
TEAM = ('team-launch', 'swarm_run', dict(cwd=WORKSPACE, agents=[
    dict(agent='developer', prompt=prompt) for prompt in (WRITER_PROMPT, READER_PROMPT)
]))


class Journey:
    def __init__(self):
        self.solo, self.follow, self.writer, self.reader = (
            Evidence.make(label) for label in ('solo', 'follow', 'east', 'west'))
        self.team_started = threading.Barrier(2, timeout=5)
        self.agent_id = self.first_run = self.continuation = None

    def install(self, cwd):
        for item in (self.solo, self.follow, self.writer, self.reader):
            item.install(cwd)

    def single(self, body, item):
        assert tool_names(body) == READERS, body.get('tools')
        if has_result(body, item.read_call):
            item.check_read(body)
            return f'{item.label} verified'
        if has_result(body, item.grep_call):
            item.check_grep(body)
            return calls(item.read_call)
        if has_result(body, item.glob_call):
            item.check_glob(body)
            return calls(item.grep_call)
        self.fresh(body)
        return calls(item.glob_call)

    def fresh(self, body):
        wire = json.dumps(body)
        assert 'You are a developer agent focused on implementing code changes' in wire, body['input']
        for item in (self.solo, self.follow, self.writer, self.reader):
            assert all(secret not in wire for secret in
                       (item.filename, item.read_nonce, item.grep_nonce, item.decoy_nonce)), body['input']

    def team(self, body, writer):
        assert tool_names(body) == READERS | BOARD, body.get('tools')
        item = self.writer if writer else self.reader
        other_prompt = READER_PROMPT if writer else WRITER_PROMPT
        assert other_prompt not in json.dumps(body['input']), body['input']
        if not has_result(body, item.glob_call):
            self.fresh(body)
            # Release neither first provider request until both are in flight.
            # This is a deterministic check that the roster is truly concurrent.
            self.team_started.wait()
            return calls(item.glob_call, item.grep_call)

        item.check_glob(body)
        grep_nonce = item.check_grep(body)
        east_message = f'East found {self.writer.grep_nonce}'
        west_message = f'West read {self.reader.read_nonce} and saw {east_message}'
        east_post = ('east-post', 'board_post', {'message': f'East found {grep_nonce}'})
        west_read = ('west-board-read', 'board_read', {'after': 1, 'wait_ms': 4500})
        east_read = ('east-board-read', 'board_read', {'after': 2, 'wait_ms': 4500})
        if not has_result(body, item.read_call):
            return calls(item.read_call, east_post if writer else west_read)

        read_nonce = item.check_read(body)
        if writer:
            assert json.loads(replay(body, east_post)) == {'id': 2}
            if not has_result(body, east_read):
                return calls(east_read)
            page = json.loads(replay(body, east_read))
            assert page == {'posts': [{'id': 3, 'from': 'w02', 'message': west_message}],
                            'more': False}, page
        else:
            page = json.loads(replay(body, west_read))
            assert page == {'posts': [{'id': 2, 'from': 'w01', 'message': east_message}],
                            'more': False}, page
            # The second worker replies with both its own fresh read proof and
            # the message extracted from the shared board, not another prompt.
            west_post = ('west-post', 'board_post', {
                'message': f'West read {read_nonce} and saw {page["posts"][0]["message"]}',
            })
            if not has_result(body, west_post):
                return calls(west_post)
            assert json.loads(replay(body, west_post)) == {'id': 3}
        return f'{item.label} verified'

    def reply(self, body, _index):
        pinned(body)
        prompt = last_user(body)
        if prompt == SINGLE_PROMPT:
            return self.single(body, self.solo)
        if CONTINUE_PROMPT in prompt:
            assert SINGLE_PROMPT in prompt and 'solo verified' in prompt, prompt
            return self.single(body, self.follow)
        if prompt in (WRITER_PROMPT, READER_PROMPT):
            return self.team(body, writer=prompt == WRITER_PROMPT)

        assert prompt == QUESTION, prompt
        assert READERS | {'spawn_agent', 'continue_agent', 'swarm_run'} <= tool_names(body)
        last = body['input'][-1]
        if last.get('role') == 'user':
            assert SYSTEM in json.dumps(body), body['input']
            defs = {tool['name']: tool['parameters'] for tool in body['tools']}
            for name in ('spawn_agent', 'swarm_run'):
                assert defs[name]['properties'].get('cwd', {}).get('type') == 'string', (
                    f'{name} must advertise a scoped cwd', defs[name])
                assert 'cwd' not in defs[name]['required'], defs[name]
            roster = defs['swarm_run']['properties']['agents']['items']
            assert set(roster['properties']) == {'agent', 'prompt'}, roster
            return calls(SPAWN)
        if last['call_id'] == SPAWN[0]:
            receipt = json.loads(replay(body, SPAWN))
            self.check_single(receipt, generation=1, output='solo verified')
            self.agent_id, self.first_run = receipt['agent_id'], receipt['run_id']
            self.continuation = ('single-continue', 'continue_agent', {
                'agent_id': self.agent_id, 'instructions': CONTINUE_PROMPT, 'wait': 15,
            })
            return calls(self.continuation)
        if last['call_id'] == self.continuation[0]:
            receipt = json.loads(replay(body, self.continuation))
            self.check_single(receipt, generation=2, output='follow verified')
            assert receipt['agent_id'] == self.agent_id and receipt['run_id'] != self.first_run, receipt
            return calls(TEAM)

        receipt = json.loads(replay(body, TEAM))
        assert receipt['members'] == [
            dict(id=member_id, agent='developer', provider='chatgpt', model=MODEL,
                 status='completed', output=output, error='')
            for member_id, output in [('w01', 'east verified'), ('w02', 'west verified')]
        ], receipt
        # File and board tool results belong in each worker's local conversation,
        # not in the parent's request unless a worker chose to return them.
        parent_wire = json.dumps(body['input'])
        for item in (self.solo, self.follow, self.writer, self.reader):
            assert all(secret not in parent_wire for secret in
                       (item.filename, item.read_nonce, item.grep_nonce, item.decoy_nonce)), parent_wire
        return ANSWER

    @staticmethod
    def check_single(receipt, generation, output):
        assert receipt['agent_id'] and receipt['run_id'], receipt
        assert receipt['run_generation'] == generation, receipt
        assert receipt['status'] == 'completed' and receipt['output'].strip() == output, receipt
        assert (receipt['read_ok'], receipt['read_error']) == (3, 0), receipt


def journey(binary):
    scenario = Journey()
    with ReadersFixture(binary, scenario.reply) as fixture:
        scenario.install(fixture.cwd)
        with fixture.launch() as tty:
            opt_in(tty, fixture)
            tty.send((QUESTION + '\r').encode())
            approve(tty, fixture, 'spawn_agent', SPAWN[2], expected_posts=1)
            approve(tty, fixture, 'continue_agent', lambda: scenario.continuation[2], expected_posts=6)
            approve(tty, fixture, 'swarm_run', TEAM[2], expected_posts=11)
            tty.expect(ANSWER, timeout=12)
            tty.expect_idle(timeout=5)
            visible = tty.frame.visible_history()
            assert all(f'Allow {name}?' not in visible for name in (*READERS, *BOARD)), visible
            for item in (scenario.solo, scenario.follow, scenario.writer, scenario.reader):
                assert all(secret not in visible for secret in
                           (item.filename, item.read_nonce, item.grep_nonce, item.decoy_nonce)), visible
            tty.send(b'/quit\r')
        assert fixture.posts == 20 and fixture.peak >= 2, (fixture.posts, fixture.peak)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error('binary must be an absolute path')
    journey(args.binary)
    print('OK: approved native reads by single, continued, and concurrent board workers')
