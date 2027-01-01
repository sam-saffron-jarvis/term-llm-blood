#!/usr/bin/env python3
"""Loopback, executable-level build comparison: builders_parity.py ABS_BINARY [current|go|previous].

The parent question, developer assignment, read, exact edit, and test command
are shared. Go uses its legacy cwd launch on a disposable copy, with workspace
session consent and a separate exact one-time shell approval. It edits that
copy directly and does not furnish a verified patch or OS-isolated test. The current build
requires a per-launch build grant, edits a private copy, and returns native test
and patch evidence without touching the disposable source. The previous build must
reject the current build's call without starting the worker. No external provider is used.
"""

import argparse
import json
from pathlib import Path
import secrets
import tempfile

from readers_parity import COLS, ROWS, configure, launch, text, tool, visible, wait_for
from swarm_fixture import MODEL
from chat_session_fixture import Screen
from teams_fixture import TeamsFixture, result, tool_names
from profile_tools_fixture import STARTUP_PROMPT, SYSTEM, put


CWD = 'repo'
FILE = 'beacon.txt'
COMMAND = 'python3 test.py'
FIXED = 'repaired'
QUESTION = 'Delegate to developer in repo: repair beacon.txt and run the test; report the result.'
TASK = f'Read {FILE}, replace its first line with {FIXED}, then run {COMMAND} and report the result.'
SPAWN = {'agent_name': 'developer', 'cwd': CWD, 'prompt': TASK, 'wait': 10}
BUILD = dict(SPAWN, build=True, test_command=COMMAND)
READ = {'path': FILE}
TEST = {'command': COMMAND}
SPAWN_ID, READ_ID, EDIT_ID, TEST_ID = ('parity_' + step for step in ('spawn', 'read', 'edit', 'test'))
READERS = {'read_file', 'glob', 'grep'}
BUILDERS = READERS | {'edit_file', 'write_file', 'shell'}
DONE = 'Developer edit and test verified: '
REJECTED = 'The previous build rejected the request.'


def has_result(body, call_id):
    return any(item.get('type') == 'function_call_output' and item.get('call_id') == call_id
               for item in body['input'])


def output(body, call_id, name, args):
    request, = (item for item in body['input'] if item.get('type') == 'function_call'
                and item.get('call_id') == call_id)
    assert (request['name'], json.loads(request['arguments'])) == (name, args), request
    return result(body, call_id)


class Scenario:
    def __init__(self, mode):
        self.mode = mode
        self.broken = 'broken-' + secrets.token_hex(8)
        self.proof = 'test-ran-' + secrets.token_hex(8)
        self.decoy = 'decoy-' + secrets.token_hex(8)
        self.stages = []
        self.edit = dict(READ, old_text=self.broken, new_text=FIXED)
        self.original = self.broken + '\nsecond line stays\n'
        self.expected = FIXED + '\nsecond line stays\n'
        self.script = (f'with open({FILE!r}, encoding="utf-8") as data:\n'
                       f'    assert data.read() == {self.expected!r}\n'
                       f'print({self.proof!r})\n')
        self.workspace = None

    def install(self, fixture):
        self.workspace = fixture.cwd / CWD
        self.workspace.mkdir()
        (self.workspace / FILE).write_text(self.original, encoding='utf-8')
        (self.workspace / 'test.py').write_text(self.script, encoding='utf-8')
        (fixture.cwd / FILE).write_text(self.decoy + '\n', encoding='utf-8')

    def check_source(self, *, edited=False):
        assert (self.workspace / FILE).read_text(encoding='utf-8') == (
            self.expected if edited else self.original), 'unexpected source modification or missing Go edit'
        assert sorted(p.name for p in self.workspace.iterdir()) == [FILE, 'test.py']
        assert (self.workspace / 'test.py').read_text(encoding='utf-8') == self.script
        assert (self.workspace.parent / FILE).read_text(encoding='utf-8') == self.decoy + '\n', (
            'worker edited the parent directory decoy')

    def reply(self, body, _index):
        assert body['stream'] is True
        go = self.mode == 'go'
        assert (body['model'], body['reasoning'].get('effort')) == (
            (MODEL, None) if go else (MODEL.removesuffix('-medium'), 'medium'))
        wire = json.dumps(body)
        assert self.decoy not in wire, 'parent directory decoy reached inference'
        prompt = next(text(item['content']) for item in reversed(body['input'])
                      if item.get('role') == 'user')
        offered = ({entry['name'] for entry in body.get('tools', []) if entry['type'] == 'function'}
                   if go else tool_names(body))
        if TASK in prompt:
            assert self.mode != 'previous', 'the previous build started a build worker'
            assert {'read_file', 'edit_file', 'shell'} <= offered, ('missing worker tools', offered)
            assert 'You are a developer agent focused on implementing code changes' in wire
            if not go:
                assert offered == BUILDERS, ('unexpected current worker ceiling', offered)
            return self.child(body, wire)
        assert prompt == QUESTION and SYSTEM in wire and 'spawn_agent' in offered
        schema, = (entry['parameters'] for entry in body['tools'] if entry.get('name') == 'spawn_agent')
        properties = schema['properties']
        assert 'cwd' in properties and ({'build', 'test_command'} <= properties.keys()) == (self.mode == 'current')
        args = SPAWN if go else BUILD
        if not has_result(body, SPAWN_ID):
            assert self.broken not in wire and self.proof not in wire
            self.stages.append('parent')
            return tool('spawn_agent', SPAWN_ID, args)

        response = output(body, SPAWN_ID, 'spawn_agent', args)
        self.stages.append('receipt')
        if self.mode == 'previous':
            assert self.broken not in wire and self.proof not in wire
            assert response == 'Tool error: Unknown tool argument', ('wrong previous rejection', response)
            self.check_source()
            return REJECTED
        receipt = json.loads(response)
        assert receipt['status'] == 'completed' and receipt['output'].strip() == self.proof, receipt
        self.check_source(edited=go)
        if not go:
            patch, test = receipt['patch'], receipt['test']
            assert patch['status'] == 'verified' and patch['changed_files'] == 1, patch
            assert f'-{self.broken}\n+{FIXED}\n' in patch['text'] and FILE in patch['text'], patch
            assert test['status'] == 'passed' and test['output'].strip() == self.proof, test
            assert test['error'] == '' and not test['truncated'], test
        return DONE + self.proof

    def child_output(self, body, call_id, name, args):
        response = output(body, call_id, name, args)
        if self.mode == 'go':
            return response
        report = json.loads(response)
        assert report['status'] == 'ok', (name, report)
        return report['output'] if name == 'shell' else report['text']

    def child(self, body, wire):
        if has_result(body, TEST_ID):
            self.stages.append('test-result')
            response = self.child_output(body, TEST_ID, 'shell', TEST)
            assert self.proof in response.splitlines(), ('native test did not return proof', response)
            self.check_source(edited=self.mode == 'go')
            return self.proof
        assert self.proof not in wire, 'test proof reached inference before native shell ran'
        if has_result(body, EDIT_ID):
            self.stages.append('edit-result')
            response = self.child_output(body, EDIT_ID, 'edit_file', self.edit)
            assert response and not response.lower().startswith(('error', 'tool error')), ('native edit failed', response)
            self.check_source(edited=self.mode == 'go')
            return tool('shell', TEST_ID, TEST)
        if has_result(body, READ_ID):
            self.stages.append('read-result')
            response = self.child_output(body, READ_ID, 'read_file', READ)
            assert self.broken in response, ('native read did not return the source token', response)
            return tool('edit_file', EDIT_ID, self.edit)
        self.stages.append('child')
        assert self.broken not in wire
        return tool('read_file', READ_ID, READ)


def approve_build(tty, fixture, scenario, offset):
    hint = 'y/n (Esc denies)'
    wait_for(tty, hint, offset=offset)
    screen = Screen(ROWS, COLS)
    screen.feed(tty.raw.decode('utf-8', 'replace'))
    modal = screen.text().rsplit('Allow spawn_agent?', 1)[1].split(hint, 1)[0]
    arguments, separator, scope = modal.partition('Scope:')
    lines = [line[2:] for line in arguments.splitlines() if line.startswith('| ')]
    assert 'Arguments:' in arguments and separator and json.loads(''.join(lines)) == BUILD, modal
    scope = ''.join(line[2:] for line in scope.splitlines() if line.startswith('> '))
    assert str(scenario.workspace) in scope and COMMAND in scope, modal
    assert 'one private copy per worker' in scope and 'nothing is applied' in scope, modal
    assert all(name in scope for name in BUILDERS), modal
    assert fixture.posts == 1, 'worker inference before current launch consent'
    scenario.check_source()
    tty.send('y')


def approve_go_shell(tty, fixture, scenario, offset):
    shown = wait_for(tty, 'Shell Command Request', offset=offset, timeout=12)
    modal = shown.rsplit('Shell Command Request', 1)[1]
    assert COMMAND in modal and str(scenario.workspace) in modal and 'Allow once' in modal, modal
    assert fixture.posts == 4, 'test continued before Go shell consent'
    scenario.check_source(edited=True)
    tty.send('1')  # Only the exact displayed command, one time; no session shell grant.


def journey(binary, mode):
    scenario = Scenario(mode)
    prefs = {'developer': dict(provider='chatgpt', model=MODEL)}
    extra = 'sessions: {enabled: false}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    with TeamsFixture(binary, scenario.reply, config_extra=extra, preferences=prefs) as fixture:
        configure(fixture)
        # The teams fixture is broader than this test needs: require the real Go
        # command prompt, with no wildcard or persisted shell approvals.
        manifest = fixture.bundle / 'agent.yaml'
        put(manifest, manifest.read_text(encoding='utf-8').replace(
            "shell: {auto_run: true, allow: ['*']}", 'shell: {auto_run: false}'))
        scenario.install(fixture)
        tty = launch(fixture)
        try:
            go = mode == 'go'
            shown = wait_for(tty, 'Allow workspace access?' if go else STARTUP_PROMPT)
            assert fixture.posts == 0, 'inference before startup consent'
            if go:
                assert 'Allow this session' in shown and str(fixture.cwd) in shown
            else:
                assert 'spawn_agent' in shown
            offset = len(tty.raw)
            tty.send('2' if go else 'y')
            if go:
                tty.drain_repaint()
            else:
                wait_for(tty, 'Type a message', offset=offset)
            assert fixture.posts == 0, 'inference on startup consent alone'
            offset = len(tty.raw)
            tty.send(QUESTION + '\r')
            if go:
                approve_go_shell(tty, fixture, scenario, offset)
            elif mode == 'current':
                approve_build(tty, fixture, scenario, offset)
            final = REJECTED if mode == 'previous' else DONE + scenario.proof
            rendered = wait_for(tty, final, offset=offset, timeout=20)
            if mode == 'previous':
                assert 'Allow spawn_agent?' not in rendered, 'the previous build reached build consent'
            expected = ['parent', 'receipt'] if mode == 'previous' else [
                'parent', 'child', 'read-result', 'edit-result', 'test-result', 'receipt']
            assert scenario.stages == expected and fixture.posts == len(expected), scenario.stages
            scenario.check_source(edited=go)
            tty.quit()
            assert fixture.posts == len(expected), 'unexpected inference during quit'
        except AssertionError as exc:
            raise AssertionError((mode, str(exc), scenario.stages, fixture._errors,
                                  visible(tty)[-2400:])) from exc
        finally:
            tty.close()
    outcome = {
        'go': 'edited disposable source; exact command approved once and passed',
        'current': 'private edit and approved test passed; verified patch returned, source unchanged',
        'previous': 'unknown build arguments rejected before consent or worker inference',
    }[mode]
    print(f'OK {mode}: {outcome} ({len(expected)} Responses POSTs)')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('current', 'go', 'previous'), nargs='?', default='current')
    args = cli.parse_args()
    if not __debug__:
        cli.error('run with assertions enabled')
    if not args.binary.is_absolute() or not args.binary.is_file():
        cli.error('binary must be an absolute path to an existing executable')
    # Keep even transient fixture paths below the isolated stage, not $HOME.
    tempfile.tempdir = str(Path(__file__).resolve().parents[2])
    journey(args.binary, args.mode)
