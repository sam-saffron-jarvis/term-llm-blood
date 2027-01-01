#!/usr/bin/env python3
"""Offline executable-level workspace reader differential: readers_parity.py ABS_BINARY [current|previous|go].

All modes send the same installed parent profile, PTY prompt, and spawn_agent
call to the binary under test. The synthetic peer never supplies the fixture
literal until it has observed that literal in the child's native read result.
The Go comparator demonstrates relative cwd resolution, not the current build's tighter
read-only authority or per-launch consent.
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import pty
import secrets
import struct
import termios
import time

from swarm_fixture import MODEL
from chat_session_fixture import Screen
from teams_fixture import TeamsFixture, result, tool_names
from test_model_switch_journey import ESCAPE, Terminal
from profile_tools_fixture import AGENT, STARTUP_PROMPT, SYSTEM


ROWS, COLS = 44, 165
READERS = {'read_file', 'glob', 'grep'}
QUESTION = 'Delegate to developer in repo and report the exact contents of beacon.txt.'
TASK = 'Use read_file on beacon.txt in your current workspace; return its value.'
SPAWN = {'agent_name': 'developer', 'cwd': 'repo', 'prompt': TASK, 'wait': 10}
READ = {'path': 'beacon.txt'}
SPAWN_ID = 'parity_spawn'
READ_ID = 'parity_read'
REPORTED = 'Delegated value: '
REJECTED = 'Baseline rejected workspace delegation.'


def tool(name, call_id, args):
    item = dict(id='fc_' + call_id, type='function_call', call_id=call_id,
                name=name, status='completed', arguments=json.dumps(args))
    return [
        dict(type='response.output_item.added', output_index=0,
             item=dict(item, status='in_progress', arguments='')),
        dict(type='response.function_call_arguments.delta', output_index=0,
             item_id=item['id'], delta=item['arguments']),
        dict(type='response.output_item.done', output_index=0, item=item),
        dict(type='response.completed', response=dict(
            id='resp_' + call_id, status='completed', output=[item],
            usage=dict(input_tokens=13, output_tokens=7, total_tokens=20))),
    ]


def text(value):
    return ''.join(part['text'] for part in value) if isinstance(value, list) else value


class Scenario:
    def __init__(self, mode):
        self.mode = mode
        self.literal = 'beacon-' + secrets.token_hex(16)
        self.decoy = 'decoy-' + secrets.token_hex(16)
        self.observed = None
        self.stages = []

    def reply(self, body, _index):
        assert body['stream'] is True, 'expected streaming Responses request'
        wire = json.dumps(body)
        assert self.decoy not in wire, 'parent-directory decoy reached inference'
        # Go forwards the configured selector verbatim for this synthetic model;
        # the Blood adapter normalizes the same selector into model plus effort.
        model = MODEL if self.mode == 'go' else MODEL.removesuffix('-medium')
        effort = None if self.mode == 'go' else 'medium'
        assert (body['model'], body['reasoning'].get('effort')) == (model, effort), (
            'route model/effort changed', body['model'], body['reasoning'])
        prompt = next(text(item['content']) for item in reversed(body['input'])
                      if item.get('role') == 'user')
        child = TASK in prompt
        assert child or prompt == QUESTION, 'unexpected user input'
        offered = ({entry['name'] for entry in body.get('tools', []) if entry['type'] == 'function'}
                   if self.mode == 'go' else tool_names(body))
        if child:
            assert self.mode != 'previous', 'the previous build unexpectedly started a worker'
            assert 'read_file' in offered, 'worker was not offered read_file'
            assert 'You are a developer agent focused on implementing code changes' in wire, (
                'built-in developer system prompt missing')
            if self.mode == 'current':
                assert offered == READERS, ('workspace reader tool roster', sorted(offered))
        else:
            assert {*READERS, 'spawn_agent'} <= offered, 'parent lacks intended capabilities'
            assert SYSTEM in wire, 'installed parent profile was not loaded'
            schema, = (entry['parameters'] for entry in body['tools']
                       if entry.get('name') == 'spawn_agent')
            assert ('cwd' in schema['properties']) == (self.mode != 'previous'), 'cwd schema mismatch'

        call_id = READ_ID if child else SPAWN_ID
        has_result = any(item.get('type') == 'function_call_output' and item.get('call_id') == call_id
                         for item in body['input'])
        if not has_result:
            assert self.literal not in wire, 'literal present before native tool execution'
            self.stages.append('child' if child else 'parent')
            return tool('read_file', READ_ID, READ) if child else tool('spawn_agent', SPAWN_ID, SPAWN)

        output = result(body, call_id)
        if child:
            self.stages.append('read')
            assert output.strip() == f'1: {self.literal}', 'native read did not return workspace literal'
            self.observed = output.strip().split(': ', 1)[1]
            return self.observed

        self.stages.append('receipt')
        if self.mode == 'previous':
            assert self.literal not in wire and self.observed is None
            assert output == 'Tool error: Unknown tool argument', ('unexpected previous failure', output)
            return REJECTED

        assert self.observed is not None, 'parent received a receipt without a child read'
        receipt = json.loads(output)
        assert receipt['status'] == 'completed' and receipt['output'].strip() == self.observed, (
            'parent did not receive the actual worker output')
        if self.mode == 'current':
            assert (receipt['read_ok'], receipt['read_error']) == (1, 0)
        return REPORTED + self.observed


def configure(fixture):
    # Go probes the Responses WebSocket endpoint before falling back to SSE,
    # and separately discovers models. Never redirect or contact an upstream.
    fixture.discovery['providers'][0]['routes'][0]['websocket'] = False
    cls = fixture.server.RequestHandlerClass
    get = cls.do_GET

    def do_get(handler):
        path = handler.path.split('?', 1)[0]
        if path not in (fixture.path, fixture.prefix + 'models'):
            return get(handler)
        with fixture._changed:
            handler.record()
        if path == fixture.path:
            handler.send_body(426, b'{}')
        else:
            handler.send_body(200, b'{"models":[]}')

    cls.do_GET = do_get
    fixture.env['PWD'] = str(fixture.cwd)


def launch(fixture):
    pid, fd = pty.fork()
    if pid == 0:
        try:
            # Use the same command line for every executable.
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack('HHHH', ROWS, COLS, 0, 0))
            os.chdir(fixture.cwd)
            os.execve(fixture.binary, [fixture.binary, 'chat', '@' + AGENT], fixture.env)
        finally:
            os._exit(111)
    os.set_blocking(fd, False)
    return Terminal(pid, fd)


def visible(tty, offset=0):
    return ESCAPE.sub(b'', tty.raw[offset:]).decode('utf-8', 'replace')


def wait_for(tty, *markers, offset=0, timeout=12):
    deadline = time.monotonic() + timeout
    while True:
        current = visible(tty, offset)
        if any(marker in current for marker in markers):
            tty.drain_repaint()
            return visible(tty, offset)
        left = deadline - time.monotonic()
        assert left > 0 and not tty.eof, ('terminal marker not found', markers)
        tty.pump(min(.1, left))


def journey(binary, mode):
    scenario = Scenario(mode)
    extra = '''\
sessions: {enabled: false}
lifecycle: {enabled: false}
auto_compact: false
'''
    prefs = {'developer': dict(provider='chatgpt', model=MODEL)}
    with TeamsFixture(binary, scenario.reply, config_extra=extra,
                    preferences=prefs) as fixture:
        configure(fixture)
        workspace = fixture.cwd / SPAWN['cwd']
        workspace.mkdir()
        (workspace / READ['path']).write_text(scenario.literal, encoding='utf-8')
        (fixture.cwd / READ['path']).write_text(scenario.decoy, encoding='utf-8')
        tty = launch(fixture)
        try:
            startup = 'Allow workspace access?' if mode == 'go' else STARTUP_PROMPT
            shown = wait_for(tty, startup)
            assert fixture.posts == 0, 'inference before startup consent'
            if mode == 'go':
                assert 'Allow this session' in shown and str(fixture.cwd) in shown
            else:
                assert 'spawn_agent' in shown
            offset = len(tty.raw)
            tty.send('2' if mode == 'go' else 'y')
            if mode == 'go':
                tty.drain_repaint()  # Go may retain the same editor line after removing its modal.
            else:
                wait_for(tty, 'Type a message', offset=offset)
            assert fixture.posts == 0, 'inference on startup consent alone'
            offset = len(tty.raw)
            tty.send(QUESTION + '\r')
            if mode == 'current':
                wait_for(tty, 'y/n (Esc denies)', offset=offset)
                # The modal uses absolute cursor positioning, not newlines.
                # Decode the actual frame before comparing its exact arguments.
                screen = Screen(ROWS, COLS)
                screen.feed(tty.raw.decode('utf-8', 'replace'))
                approval = screen.text().rsplit('Allow spawn_agent?', 1)[1].split('y/n (Esc denies)', 1)[0]
                arguments, separator, scope = approval.partition('Scope:')
                scope = ''.join(line[2:] for line in scope.splitlines() if line.startswith('> '))
                assert 'Arguments:' in arguments and separator and str(workspace) in scope
                assert 'read-only workspace' in scope.lower() and 'selected provider' in scope, (
                    'launch approval omits workspace purpose or destination')
                assert all(name in scope for name in READERS), 'approval omits effective readers'
                lines = [line[2:] for line in arguments.splitlines() if line.startswith('| ')]
                assert json.loads(''.join(lines)) == SPAWN, 'approval changed submitted arguments'
                assert fixture.posts == 1, 'worker inference before launch consent'
                tty.send('y')
            final = REJECTED if mode == 'previous' else REPORTED + scenario.literal
            rendered = wait_for(tty, final, offset=offset, timeout=25)
            if mode == 'previous':
                assert 'Allow spawn_agent?' not in rendered, 'invalid cwd unexpectedly reached consent'
            expect = ['parent', 'receipt'] if mode == 'previous' else ['parent', 'child', 'read', 'receipt']
            assert scenario.stages == expect and fixture.posts == len(expect), 'unexpected journey sequence'
            tty.quit()
            assert fixture.posts == len(expect), 'unexpected inference during quit'
        except AssertionError as exc:
            # Route names, stages, and screen tail aid diagnosis. All state is synthetic.
            history = visible(tty)[-2300:]
            paths = [(req['method'], req['path'].split('?', 1)[0]) for req in fixture.traffic]
            raise AssertionError((mode, str(exc), scenario.stages, fixture._errors, paths, history)) from exc
        finally:
            tty.close()
    outcome = ('rejected before consent; no worker POST' if mode == 'previous'
               else 'fresh native read, completed child receipt, rendered parent reply')
    print(f'OK {mode}: {outcome} ({len(expect)} Responses POSTs)')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'), nargs='?', default='current')
    args = cli.parse_args()
    if not __debug__:
        cli.error('run with assertions enabled')
    if not args.binary.is_absolute() or not args.binary.is_file():
        cli.error('binary must be an absolute path to an existing executable')
    journey(args.binary, args.mode)
