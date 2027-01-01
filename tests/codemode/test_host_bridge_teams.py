#!/usr/bin/env python3
"""Real PTY → QuickJS → native workers: concurrent, board-only nonce exchange."""

import json
import secrets
import sys
from threading import Barrier, Event

from background_fixture import approve_route
from host_bridge_fixture import (HostBridgeFixture, CODE_TOOLS, MODEL, calls, enable_code, has_result,
                         last_user, receipt, replay, require_binary, send, spawn, tool_names,
                         wire_route)

WRITER = 'Take the east board assignment.'
READER = 'Take the west board assignment.'
INVALID = 'Reject three inaccessible or malformed rosters.'
DECLINE = 'Ask for permission to run the two assignments.'
START = 'Run the two approved assignments in a cell.'
WRITTEN = 'writer committed the exchange'
PIN = 'chatgpt:' + MODEL
ROSTER = {'agents': [{'agent': 'developer', 'prompt': WRITER},
                     {'agent': 'developer', 'prompt': READER, 'model': PIN, 'count': 1}]}

# Construct this inside the cell, rather than supplying a roster as an outer
# spawn_script argument. JS must receive an object with typed member fields.
BUILD_ROSTER = f'''
const agents = [{json.dumps(WRITER)}, {json.dumps(READER)}].map((prompt, index) => ({{
  agent: ['devel', 'oper'].join(''), prompt,
  ...(index === 1 ? {{model: {json.dumps(PIN)}, count: 1}} : {{}})
}}));
'''

INVALID_CELL = spawn('invalid-team', BUILD_ROSTER + '''
const errors = [];
for (const options of [
  {agents, cwd: '.'},
  {agents: [{...agents[0], count: 2}, agents[1]]},
  {agents: [agents[0], {...agents[1], prompt: 42}]}
]) {
  try {
    await swarm.run(options);
    errors.push(null);
  } catch (error) {
    errors.push(String(error));
  }
}
text(errors);
''', label='Validate rosters without launching workers', max_wait=10)

DECLINE_CELL = spawn('declined-team', BUILD_ROSTER + '''
let denied = null;
try { await swarm.run({agents}); }
catch (error) { denied = String(error); }
text({denied});
''', label='Request two board workers', max_wait=10)

START_CELL = spawn('approved-team', BUILD_ROSTER + '''
const result = await swarm.run({agents});
if (typeof result !== 'object' || !Array.isArray(result.members) ||
    typeof result.completed !== 'number') throw Error('expected a typed team receipt');
const west = result.members.find(member => member.id === 'w02');
const leaked = Object.keys(tools).filter(name =>
  ['swarm.run', 'swarm_run', 'spawn_agent', 'spawn_script', 'wait_script', 'cancel_script'].includes(name));
text({result, west: west.output, leaked});
''', label='Collect two concurrent board workers', max_wait=10)


def decode_cell(body, spec):
    cell = receipt(body, spec)
    assert cell['status'] == 'completed' and not cell.get('error'), cell
    assert isinstance(cell['cell_id'], str) and cell['cell_id'], cell
    return json.loads(cell['output'])


class Exchange:
    def __init__(self):
        self.east = 'east-' + secrets.token_hex(16)
        self.west = 'west-' + secrets.token_hex(16)
        self.peer_gate = Barrier(2, timeout=4)
        self.posted = Event()
        self.approved = Event()
        self.write = ('post-east', 'board_post', {'message': self.east})
        self.receive = ('read-east', 'board_read', {'after': 0})
        self.seen = {'east': False, 'west': False}

    def worker(self, body, is_writer):
        assert self.approved.is_set(), 'unapproved worker traffic'
        assert tool_names(body) == {'board_read', 'board_post'}, body['tools']
        first = not any(item.get('type') == 'function_call_output' for item in body['input'])
        if first:
            assert all(token not in json.dumps(body) for token in (self.east, self.west)), body
            # A sequential implementation cannot complete either first turn.
            self.peer_gate.wait()
            if is_writer:
                return calls(self.write)
            assert self.posted.wait(4), 'east worker did not complete its real board_post'
            return calls(self.receive)

        if is_writer:
            write_id = json.loads(replay(body, self.write))['id']
            assert type(write_id) is int and write_id > 0
            self.posted.set()
            receive_ack = ('read-west', 'board_read', {'after': write_id, 'wait_ms': 4000})
            if not has_result(body, receive_ack):
                return calls(receive_ack)
            page = json.loads(replay(body, receive_ack))
            posts = page['posts']
            assert len(posts) == 1 and not page['more'], page
            assert posts[0]['from'] == 'w02' and posts[0]['id'] > write_id, page
            assert posts[0]['message'] == f'{self.west} saw {self.east}', page
            self.seen['east'] = True
            return WRITTEN

        page = json.loads(replay(body, self.receive))
        posts = [post for post in page['posts'] if post['from'] == 'w01']
        assert len(posts) == 1 and posts[0]['message'] == self.east and not page['more'], page
        # Derive both the acknowledgement and the final answer from the
        # actual native board_read result, not from the fixture's expected token.
        value = posts[0]['message']
        ack = ('post-west', 'board_post', {'message': f'{self.west} saw {value}'})
        if not has_result(body, ack):
            return calls(ack)
        assert json.loads(replay(body, ack))['id'] > posts[0]['id']
        self.seen['west'] = True
        return f'west received {value}'

    def reply(self, body, _index):
        wire_route(body, PIN)
        prompt = last_user(body)
        if prompt in (WRITER, READER):
            return self.worker(body, prompt == WRITER)
        spec, answer = {
            INVALID: (INVALID_CELL, 'Invalid rosters rejected.'),
            DECLINE: (DECLINE_CELL, 'Team launch declined.'),
            START: (START_CELL, 'Team receipt delivered.'),
        }[prompt]
        assert set(CODE_TOOLS) <= tool_names(body), body['tools']
        assert self.west not in json.dumps(body), 'internal board acknowledgement leaked to parent'
        if not has_result(body, spec):
            assert self.east not in json.dumps(body), 'proof was supplied to parent before workers ran'
            return calls(spec)
        assert all(item.get('name') == 'spawn_script' for item in body['input']
                   if item.get('type') == 'function_call'), body['input']
        result = decode_cell(body, spec)
        if prompt == INVALID:
            assert len(result) == 3 and all(isinstance(error, str) and error for error in result), result
        elif prompt == DECLINE:
            error = (result['denied'] or '').lower()
            assert 'denied' in error or 'declined' in error, result
        else:
            team = result['result']
            assert isinstance(team['handle'], str) and team['handle'], team
            assert team['generation'] == 1 and team['status'] == 'completed', team
            assert team['total'] == team['completed'] == 2 and not team['error'], team
            expected = [WRITTEN, f'west received {self.east}']
            assert result['west'] == expected[1] and result['leaked'] == [], result
            assert len(team['members']) == 2, team
            for n, row in enumerate(team['members']):
                assert (row['id'], row['agent'], row['provider'], row['model'], row['effort']) == (
                    f'w0{n + 1}', 'developer', 'chatgpt', PIN, MODEL.rsplit('-', 1)[1]), row
                assert row['status'] == 'completed' and row['output'] == expected[n] and not row['error'], row
        return answer


def worker_posts(fx):
    return [last_user(body) for body in fx.requests if last_user(body) in (WRITER, READER)]


def check(binary, custom):
    exchange = Exchange()
    workspace = ('read_file', 'write_file', 'edit_file', 'glob', 'grep', 'shell')
    with HostBridgeFixture(binary, exchange.reply, enabled=workspace, delegate=True) as fx:
        assert set(fx.enabled) == {*workspace, 'spawn_agent', 'spawn_script'}
        if not custom:
            # The native team must not depend on any custom-tool declaration.
            manifest = fx.bundle / 'agent.yaml'
            prefix, raw = manifest.read_text().split('tools: ', 1)
            tools = json.loads(raw)
            del tools['custom']
            assert tools == {'enabled': list(fx.enabled)}
            manifest.write_text(prefix + 'tools: ' + json.dumps(tools) + '\n')
        # Explicit auto approval still cannot approve this bridge side effect.
        with fx.launch('--approval=auto', rows=46, cols=174) as tty:
            enable_code(tty, fx, custom=custom)
            send(tty, INVALID)
            tty.expect('Invalid rosters rejected.', timeout=12)
            tty.expect_idle(timeout=5)
            assert not worker_posts(fx) and fx.posts == 2
            assert 'Allow swarm.run?' not in tty.frame.visible_history(), 'invalid roster reached approval'

            send(tty, DECLINE)
            scope = ('board_read', 'board_post', 'No workspace access', 'tied to this cell and chat')
            routes = ('w01.', PIN, 'w02.', PIN)
            approve_route(tty, fx, 'swarm.run', ROSTER, 3, contains=scope, ordered=routes, decision=b'n')
            tty.expect('Team launch declined.', timeout=12)
            tty.expect_idle(timeout=5)
            assert not worker_posts(fx) and fx.posts == 4

            send(tty, START)
            # Set the fixture gate before the helper sends y. The helper checks
            # that no worker POST reached the peer during the disclosure.
            exchange.approved.set()
            approve_route(tty, fx, 'swarm.run', ROSTER, 5, contains=scope, ordered=routes)
            tty.expect('Team receipt delivered.', timeout=12)
            tty.expect_idle(timeout=5)
            assert worker_posts(fx).count(WRITER) == worker_posts(fx).count(READER) == 3
            assert fx.peak >= 2 and fx.posts == 12 and all(exchange.seen.values())
            assert not fx.invocations()
            send(tty, '/quit')


if __name__ == '__main__':
    binary = require_binary(sys.argv)
    check(binary, custom=True)
    check(binary, custom=False)
    print('OK: QuickJS team validation, exact approval, concurrent native board exchange and typed parent receipt')
