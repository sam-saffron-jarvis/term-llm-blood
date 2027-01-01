#!/usr/bin/env python3
"""Approve single agents and two native collaborative teams through a real chat PTY."""

import argparse
import json
from pathlib import Path
import threading

from teams_fixture import MODEL, STARTUP_PROMPT, TeamsFixture, result, tool, tool_names
from profile_tools_fixture import LOCAL_TOOLS, MEMORY_TOOLS
from test_profile_scope_journey import Transcript


FAMILY = {'spawn_agent', 'wait_agent', 'list_agents', 'continue_agent', 'cancel_agent'}
DELEGATION = FAMILY | {'swarm_run'}
OFFERED = DELEGATION | set(LOCAL_TOOLS) | set(MEMORY_TOOLS)
BOARD = {'board_post', 'board_read'}
QUESTIONS = ('Delegate the observatory checks.', 'Can you run another team?')
ANSWERS = ('Single and team checks completed.', 'The second team checks completed.')
SINGLE_PROMPT = 'Inspect solo beacon.'
SINGLE_OUTPUT = 'Solo beacon is teal.'
RESUME_PROMPT = 'Confirm solo beacon shape.'
RESUME_OUTPUT = 'Solo beacon is round.'
SPAWN = {'agent_name': 'developer', 'prompt': SINGLE_PROMPT, 'wait': 0}


def last_user(body):
    return next(item['content'] for item in reversed(body['input']) if item.get('role') == 'user')


def replay(body, name, call_id, args):
    call, outcome = body['input'][-2:]
    assert (call['type'], call['name'], call['call_id']) == ('function_call', name, call_id), call
    assert json.loads(call['arguments']) == args, call
    assert (outcome['type'], outcome['call_id']) == ('function_call_output', call_id), outcome
    return json.loads(result(body, call_id))


class Team:
    def __init__(self, round_number):
        self.write_prompt = f'Writer {round_number}: check the lens.'
        self.read_prompt = f'Reader {round_number}: check the dial.'
        self.args = {'agents': [{'agent': 'developer', 'prompt': prompt}
                                for prompt in (self.write_prompt, self.read_prompt)]}
        self.call_id = f'team-{round_number}'
        self.nonce = f'private-board-marker-{round_number}-73ab'
        self.writer_output = f'Lens check {round_number} confirmed.'
        self.reader_output = f'Dial check saw {self.nonce}.'
        self.first = threading.Barrier(2, timeout=5)

    def reply(self, body, writer):
        assert tool_names(body) == BOARD, body.get('tools')
        assert self.nonce not in last_user(body), body['input']
        assert (self.read_prompt if writer else self.write_prompt) not in json.dumps(body['input'])
        args = {'message': self.nonce} if writer else {'after': 1, 'wait_ms': 4500}
        name = 'board_post' if writer else 'board_read'
        call_id = f'{self.call_id}-{name}'
        if body['input'][-1]['type'] != 'function_call_output':
            assert self.nonce not in json.dumps(body), body['input']
            # Neither initial POST may finish until both really reached the peer.
            # This fails deterministically if the host runs the roster serially.
            self.first.wait()
            return tool(name, call_id, args)
        value = replay(body, name, call_id, args)
        if writer:
            assert value == {'id': 2}, value
            return self.writer_output
        assert value == {'posts': [{'id': 2, 'from': 'w01', 'message': self.nonce}],
                         'more': False}, value
        return self.reader_output

    def check_receipt(self, body):
        value = replay(body, 'swarm_run', self.call_id, self.args)
        assert value['members'] == [
            dict(id='w01', agent='developer', provider='chatgpt', model=MODEL,
                 status='completed', output=self.writer_output, error=''),
            dict(id='w02', agent='developer', provider='chatgpt', model=MODEL,
                 status='completed', output=self.reader_output, error=''),
        ], value


class Journey:
    def __init__(self):
        self.teams = [Team(1), Team(2)]
        self.agent_id = self.first_run = None
        self.continue_args = None

    def reply(self, body, _index):
        assert body['model'] == MODEL.removesuffix('-medium'), body['model']
        assert body['reasoning']['effort'] == 'medium', body
        prompt = last_user(body)
        for team in self.teams:
            if prompt in (team.write_prompt, team.read_prompt):
                return team.reply(body, writer=prompt == team.write_prompt)
        if prompt == SINGLE_PROMPT:
            assert not tool_names(body), body.get('tools')
            return SINGLE_OUTPUT
        if RESUME_PROMPT in prompt:
            assert not tool_names(body), body.get('tools')
            for part in ('Previous assignment:', SINGLE_PROMPT, 'Previous child output:',
                         SINGLE_OUTPUT, 'New instructions:', RESUME_PROMPT):
                assert part in prompt, prompt
            return RESUME_OUTPUT
        assert prompt in QUESTIONS, prompt
        assert tool_names(body) == OFFERED, body.get('tools')
        last = body['input'][-1]
        if prompt == QUESTIONS[1]:
            team = self.teams[1]
            if last.get('role') == 'user':
                history = [(item.get('role'), item.get('content')) for item in body['input'][:-1]
                           if item.get('role') in {'user', 'assistant'}]
                assert history == [('user', QUESTIONS[0]), ('assistant', ANSWERS[0])], history
                assert self.teams[0].nonce not in json.dumps(body['input']), body['input']
                return tool('swarm_run', team.call_id, team.args)
            team.check_receipt(body)
            return ANSWERS[1]
        if last.get('role') == 'user':
            schema, = [item['parameters'] for item in body['tools'] if item['name'] == 'swarm_run']
            assert schema['additionalProperties'] is False and schema['required'] == ['agents'], schema
            member = schema['properties']['agents']['items']
            assert member['additionalProperties'] is False, schema
            assert set(member['required']) == set(member['properties']) == {'agent', 'prompt'}, schema
            return tool('spawn_agent', 'single-start', SPAWN)
        if last['call_id'] == 'single-start':
            value = replay(body, 'spawn_agent', 'single-start', SPAWN)
            self.agent_id, self.first_run = value['agent_id'], value['run_id']
            assert self.agent_id and self.first_run and value['run_generation'] == 1, value
            return tool('wait_agent', 'single-wait', self.wait_args())
        if last['call_id'] == 'single-wait':
            value, = replay(body, 'wait_agent', 'single-wait', self.wait_args())
            self.check_single(value, self.first_run, 1, SINGLE_OUTPUT)
            self.continue_args = {'agent_id': self.agent_id, 'instructions': RESUME_PROMPT, 'wait': 5}
            return tool('continue_agent', 'single-continue', self.continue_args)
        if last['call_id'] == 'single-continue':
            value = replay(body, 'continue_agent', 'single-continue', self.continue_args)
            assert value['run_id'] and value['run_id'] != self.first_run, value
            self.check_single(value, value['run_id'], 2, RESUME_OUTPUT)
            team = self.teams[0]
            return tool('swarm_run', team.call_id, team.args)
        self.teams[0].check_receipt(body)
        return ANSWERS[0]

    def wait_args(self):
        return {'agent_ids': [self.agent_id], 'max_wait': 5}

    def check_single(self, value, run, generation, output):
        assert (value['agent_id'], value['run_id'], value['run_generation']) == (
            self.agent_id, run, generation,
        ), value
        assert value['status'] == 'completed' and value['output'].strip() == output, value
        assert (value['read_ok'], value['read_error']) == (0, 0), value


def approve(tty, fx, name, args, expected_posts):
    title = f'Allow {name}?'
    hint = 'y/n (Esc denies)'
    tty.expect(title)
    tty.expect(hint)
    shown = tty.screen().rsplit(title, 1)[1].split(hint, 1)[0]
    argument_block, scope_title, scope = shown.partition('Scope:')
    assert 'Arguments:' in argument_block and scope_title and scope.strip(), shown
    lines = [line[2:] for line in argument_block.splitlines() if line.startswith('| ')]
    expected = args() if callable(args) else args
    assert json.loads(''.join(lines)) == expected, shown
    tty.read(.15)
    assert fx.posts == expected_posts, (name, 'worker traffic before explicit approval', fx.requests)
    tty.send(b'y')


def journey(binary):
    scenario = Journey()
    with TeamsFixture(binary, scenario.reply) as fx:
        with fx.launch() as tty:
            tty.frame = trace = Transcript()
            tty.expect(STARTUP_PROMPT)
            startup = tty.screen()
            assert all(name in startup for name in OFFERED), startup
            assert 'up to 6 active' in startup and '2-8 workers' in startup, startup
            assert 'spawn_script' not in startup, startup
            assert fx.posts == 0, 'inference before session approval'
            tty.send(b'y')
            tty.expect_idle()
            assert fx.posts == 0, 'inference on session approval alone'

            tty.send((QUESTIONS[0] + '\r').encode())
            approve(tty, fx, 'spawn_agent', SPAWN, expected_posts=1)
            approve(tty, fx, 'continue_agent', lambda: scenario.continue_args, expected_posts=4)
            approve(tty, fx, 'swarm_run', scenario.teams[0].args, expected_posts=6)
            tty.expect(ANSWERS[0], timeout=12)
            tty.expect_idle()
            assert fx.posts == 11, fx.requests

            tty.send((QUESTIONS[1] + '\r').encode())
            approve(tty, fx, 'swarm_run', scenario.teams[1].args, expected_posts=12)
            tty.expect(ANSWERS[1], timeout=12)
            tty.expect_idle()
            # Tool names are visible, but neither private board content nor raw
            # worker receipts should be written by the swarm into the chat TTY.
            rendered = trace.visible_history()
            assert 'swarm_run' in rendered, rendered
            for team in scenario.teams:
                assert team.nonce not in rendered and team.writer_output not in rendered
            tty.send(b'/quit\r')
        assert fx.posts == 17 and fx.peak >= 2, (fx.posts, fx.peak)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error('binary must be an absolute path')
    journey(args.binary)
    print('OK: PTY approvals, pinned single and continued child, two fresh concurrent board teams')
