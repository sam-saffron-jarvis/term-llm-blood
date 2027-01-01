#!/usr/bin/env python3
"""Exercise native B2 builders through a real PTY and a local scripted provider."""

import argparse
import json
from pathlib import Path
import secrets
import shutil
import threading

from builders_fixture import (B2Fixture, READERS, TEST_PREFIX, WORKSPACE, WRITERS,
                        approve_build, calls, has_result, last_user, opt_in, pinned,
                        replay, replay_patch, scratch_empty, workspace_bytes)
from teams_fixture import MODEL, tool_names


SOURCE = 'src/status.txt'
CREATED = 'src/report.txt'
SCRIPT = 'test.py'
COMMAND = TEST_PREFIX + SCRIPT
BOARD = {'board_read', 'board_post'}
ANSWER = 'The isolated build receipts have been checked.'


def nonce():
    return secrets.token_hex(10)


def check_member(receipt, output, original, expected):
    assert receipt['status'] == 'completed' and receipt['output'] == output, receipt
    assert receipt['agent'] == 'developer' and receipt['provider'] == 'chatgpt', receipt
    assert receipt['model'] == MODEL and not receipt['error'], receipt
    patch = receipt['patch']
    assert patch['status'] == 'verified' and not patch['error'], patch
    assert patch['changed_files'] == sum(original.get(path) != value
                                         for path, value in expected.items()), patch
    assert replay_patch(patch['text'], original) == expected, patch
    return patch['text']


def check_schema(body, name, test=False):
    schema, = (item['parameters'] for item in body['tools'] if item['name'] == name)
    options = schema['properties']
    assert options['build']['type'] == 'boolean' and options['cwd']['type'] == 'string', schema
    assert 'build' not in schema['required'] and 'cwd' not in schema['required'], schema
    if test:
        assert options['test_command']['type'] == 'string', schema
    if name == 'swarm_run':
        assert set(options['agents']['items']['properties']) == {'agent', 'prompt'}, schema


def drive(binary, scenario, name, count, tools):
    with B2Fixture(binary, scenario.reply) as fixture:
        scenario.fixture = fixture
        source = fixture.cwd / WORKSPACE
        source.mkdir()
        (source / 'src').mkdir()
        for rel, data in scenario.original.items():
            (source / rel).write_bytes(data)
        # A wrong-root edit could otherwise silently pass if it only targets a
        # similar checkout and we didn't check the launch directory as well.
        sibling = fixture.cwd / 'src'
        sibling.mkdir()
        sibling_value = scenario.original[SOURCE] + b'decoy checkout\n'
        (sibling / 'status.txt').write_bytes(sibling_value)
        fresh = fixture.root / 'fresh-replay'
        shutil.copytree(source, fresh)

        with fixture.launch(rows=40, cols=160) as tty:
            opt_in(tty, fixture)
            tty.send((scenario.question + '\r').encode())
            approve_build(tty, fixture, name, scenario.launch[2], expected_posts=1, tools=tools)
            assert workspace_bytes(source) == scenario.original
            tty.expect(ANSWER, timeout=15)
            tty.expect_idle(timeout=5)
            visible = tty.frame.visible_history()
            assert all(f'Allow {name}?' not in visible for name in WRITERS | {'shell'}), visible
            assert fixture.posts == count, (fixture.posts, count)
            assert workspace_bytes(source) == scenario.original
            assert workspace_bytes(sibling) == {'status.txt': sibling_value}
            scratch_empty(fixture)
            tty.send(b'\x05')  # Ctrl+E: native evidence, independent of parent prose.
            tty.expect('Patch: verified | Test: ' + ('passed' if 'shell' in tools else 'not_run'))
            tty.expect('Patch JSON:')
            tty.expect('Test JSON:')
            screen = tty.screen()
            assert 'unrecognized local child receipt' not in screen, screen
            assert 'diff --git a/src/status.txt' in screen, screen
            tty.send(b'/quit\r')

        for index, (patch, expected) in enumerate(scenario.patches):
            # Apply to a real fresh copy, not the original directory or any
            # path supplied by the worker receipt. Each patch starts at base.
            target = fresh
            if index:
                target = fixture.root / f'fresh-replay-{index}'
                shutil.copytree(source, target)
            rebuilt = replay_patch(patch, workspace_bytes(target))
            for rel, data in rebuilt.items():
                (target / rel).write_bytes(data)
            assert workspace_bytes(target) == expected
        assert workspace_bytes(source) == scenario.original
        return fixture.peak


class Single:
    question = 'Run a native build worker and one exact test command.'
    prompt = 'Complete the solo build edits and run the preapproved checker.'
    output = 'Solo build finished.'

    def __init__(self):
        old = 'before-' + nonce()
        new = 'after-' + nonce()
        # No final newline in the new file; UTF-8 and terminal-safe synthetic data.
        created = 'build résumé ' + nonce()
        old_data = f'header\n{old}\nfooter\n'.encode()
        new_data = f'header\n{new}\nfooter\n'.encode()
        self.marker = 'TEST-RAN-' + nonce()
        script = (f'assert open({SOURCE!r}, "rb").read() == {new_data!r}\n'
                  f'assert open({CREATED!r}, "rb").read() == {created.encode()!r}\n'
                  f'print({self.marker!r})\n')
        self.original = {SOURCE: old_data, SCRIPT: script.encode()}
        self.expected = self.original | {SOURCE: new_data, CREATED: created.encode()}
        self.patches = []
        self.launch = ('b2-single', 'spawn_agent', dict(agent_name='developer', prompt=self.prompt,
                                                       cwd=WORKSPACE, build=True, test_command=COMMAND))
        self.edit = ('b2-edit', 'edit_file', dict(path=SOURCE, old_text=old, new_text=new))
        self.write = ('b2-write', 'write_file', dict(path=CREATED, content=created))
        self.shell = ('b2-check', 'shell', dict(command=COMMAND))

    def reply(self, body, _index):
        pinned(body)
        prompt = last_user(body)
        if prompt == self.prompt:
            assert tool_names(body) == READERS | WRITERS | {'shell'}, body.get('tools')
            if has_result(body, self.shell):
                test = json.loads(replay(body, self.shell))
                assert test['status'] == 'ok' and test['outcome'] == 'passed', test
                assert test['output'] == self.marker + '\n' and not test['truncated'], test
                return self.output
            wire = json.dumps(body)
            assert self.marker not in wire, 'test proof leaked without executing the checker'
            if has_result(body, self.write):
                write = json.loads(replay(body, self.write))
                assert write['status'] == 'ok', write
                return calls(self.shell)
            if has_result(body, self.edit):
                edit = json.loads(replay(body, self.edit))
                assert edit['status'] == 'ok', edit
                return calls(self.write)
            assert 'You are a developer agent focused on implementing code changes' in wire
            self.fixture.track_scratch(1)
            return calls(self.edit)

        assert prompt == self.question, prompt
        check_schema(body, 'spawn_agent', test=True)
        if not has_result(body, self.launch):
            return calls(self.launch)
        receipt = json.loads(replay(body, self.launch))
        patch = check_member(receipt, self.output, self.original, self.expected)
        test = receipt['test']
        assert test['status'] == 'passed' and test['output'] == self.marker + '\n', test
        assert not test['truncated'] and not test['error'], test
        assert 'TEST-RAN-' not in patch, 'checker output belongs to test evidence, not generated changes'
        self.patches.append((patch, self.expected))
        return ANSWER


class Concurrent:
    question = 'Run two native developers with isolated builds of the same source.'
    prompts = ('Build the left variant.', 'Build the right variant.')

    def __init__(self, with_test=False):
        self.with_test = with_test
        old = 'shared-' + nonce()
        self.original = {SOURCE: f'header\n{old}\n'.encode()}
        self.reads = [(f'b2-team-read-{i}', 'read_file', dict(path=SOURCE, start_line=2, end_line=2))
                      for i in range(len(self.prompts))]
        self.patches = []
        self.barrier = threading.Barrier(2, timeout=6)
        self.variants = ['left-' + nonce(), 'right-' + nonce()]
        self.edits = [(f'b2-team-edit-{i}', 'edit_file', dict(path=SOURCE, old_text=old, new_text=value))
                      for i, value in enumerate(self.variants)]
        self.launch = ('b2-team', 'swarm_run', dict(cwd=WORKSPACE, build=True, agents=[
            dict(agent='developer', prompt=prompt) for prompt in self.prompts]))

        self.signal = 'ready-' + nonce()
        self.board = [('b2-post', 'board_post', dict(message=self.signal)),
                      ('b2-read', 'board_read', dict(after=1, wait_ms=3500))]
        self.shell = ('team-check', 'shell', dict(command=COMMAND))
        if with_test:
            self.launch[2]['test_command'] = COMMAND
            self.original[SCRIPT] = f'print(open({SOURCE!r}).read().splitlines()[1])\n'.encode()

    def reply(self, body, _index):
        pinned(body)
        prompt = last_user(body)
        if prompt in self.prompts:
            i = self.prompts.index(prompt)
            assert tool_names(body) == READERS | WRITERS | BOARD | ({'shell'} if self.with_test else set()), body.get('tools')
            assert self.variants[1 - i] not in json.dumps(body['input']), body['input']
            if has_result(body, self.edits[i]):
                edit = json.loads(replay(body, self.edits[i]))
                assert edit['status'] == 'ok', edit
                if self.with_test:
                    if not has_result(body, self.shell):
                        return calls(self.shell)
                    check = json.loads(replay(body, self.shell))
                    assert check['outcome'] == 'passed' and check['output'] == self.variants[i] + '\n', check
                return f'Variant {i} finished.'
            if has_result(body, self.reads[i]):
                read = json.loads(replay(body, self.reads[i]))
                assert read['status'] == 'ok' and self.edits[i][2]['old_text'] in read['text'], read
                board = json.loads(replay(body, self.board[i]))
                if i == 0:
                    assert board == {'id': 2}, board
                else:
                    assert board['posts'] == [{'id': 2, 'from': 'w01', 'message': self.signal}], board
                return calls(self.edits[i])
            # Both children must reach their first provider call before either
            # may edit; receipt checks then require both independent old bytes.
            self.barrier.wait()
            self.fixture.track_scratch(2)
            return calls(self.reads[i], self.board[i])

        assert prompt == self.question, prompt
        check_schema(body, 'swarm_run')
        if not has_result(body, self.launch):
            return calls(self.launch)
        members = json.loads(replay(body, self.launch))['members']
        assert [member['id'] for member in members] == ['w01', 'w02'], members
        for i, receipt in enumerate(members):
            expected = self.original | {SOURCE: f'header\n{self.variants[i]}\n'.encode()}
            patch = check_member(receipt, f'Variant {i} finished.', self.original, expected)
            if self.with_test:
                assert receipt['test']['status'] == 'passed', receipt['test']
                assert receipt['test']['output'] == self.variants[i] + '\n', receipt['test']
            else:
                assert receipt['test']['status'] == 'not_run', receipt['test']
            assert self.variants[1 - i] not in patch, patch
            self.patches.append((patch, expected))
        return ANSWER


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error('binary must be an absolute path')
    drive(args.binary, Single(), 'spawn_agent', 6, READERS | WRITERS | {'shell'})
    assert drive(args.binary, Concurrent(), 'swarm_run', 8, READERS | WRITERS) >= 2
    assert drive(args.binary, Concurrent(True), 'swarm_run', 10, READERS | WRITERS | {'shell'}) >= 2
    print('OK: PTY-approved isolated edit, write, test and independent single/team patch replay')
