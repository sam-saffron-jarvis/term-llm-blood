#!/usr/bin/env python3
"""Offline undo/redo differential: recovery_parity.py ABS_BINARY go|previous|current.

Two isolated journeys per version: /undo then restart, and /undo /redo
then restart. Both seed the same real read/write turns, reopen to issue the
commands, then cold-reopen and send the same probe to the loopback peer. Go grants ephemeral workspace
access and puts the undone prompt back in the composer; Blood uses separate
profile, continuity, and write consent and does not restore an editable draft.
"""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import time

from readers_parity import configure, text, tool
from background_fixture import wire_route
from background_parity import one_tool_pair
from continuity_fixture import ContinuityFixture, MODEL, enable_continuity, enable_profile, put, send
from continuity_parity import go_workspace, session_id
from swarm_fixture import RESPONSES_PATH

READ = 'Read the local archive beacon; acknowledge without quoting it.'
WRITE = 'Write the local archive receipt; acknowledge without quoting it.'
PROBE = 'Check the active history for the beacon and receipt. Do not use any tools.'
READ_REPLY = 'Archive beacon inspected without quoting it.'
WRITE_REPLY = 'Archive receipt stored without quoting it.'
READ_ID, WRITE_ID = 'archive_read', 'archive_write'
READ_ARGS = {'path': 'archive-beacon.txt'}
UNDO = 'Removed the latest turn.'
REDO = 'Restored the undone turn.'
UNKNOWN = 'Unknown command'
CONFIG = 'sessions: {enabled: true}\nlifecycle: {enabled: false}\nauto_compact: false\n'


def go_resume(tty, fx):
    # Depending on the saved turn state, Go may not need to prompt again.
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        screen = tty.screen()
        if 'Allow workspace access?' in screen:
            go_workspace(tty, fx)
            return
        if READ_REPLY in screen and 'Type a message...' in screen and not tty.read(.15):
            return
        tty.read(.05)
    raise AssertionError(('Go resume did not become ready', tty.screen()))


def go_ready(tty):
    # Go can render the answer while the streamed turn is still being saved.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        footer = tty.screen().splitlines()[-1]
        if not re.search(r'\b(?:Thinking|Responding|\d+ bg)\b', footer) and not tty.read(.10):
            return
        tty.read(.05)
    raise AssertionError(('Go turn still active', tty.screen()))


class Journey:
    def __init__(self, mode, redo):
        self.mode = mode
        self.redo = redo
        self.beacon = 'beacon-' + secrets.token_hex(10)
        self.write_args = {'path': 'archive-receipt.txt',
                           'content': 'receipt-' + secrets.token_hex(10) + '\n'}
        self.receipt_in_history = redo or mode == 'previous'
        self.answer = ('Active history has the beacon and receipt.' if self.receipt_in_history
                       else 'Active history has the beacon but no receipt.')
        self.read_output = self.write_output = None
        self.turns = []
        self.title_calls = 0

    def read_pair(self, body):
        value = text(one_tool_pair(body, 'read_file', READ_ID, READ_ARGS))
        assert value.strip() == '1: ' + self.beacon, value
        return value

    def write_pair(self, body):
        return text(one_tool_pair(body, 'write_file', WRITE_ID, self.write_args))

    def reply(self, body, _index):
        if self.mode == 'go':
            assert (body['model'], body.get('stream')) == (MODEL, True), body.get('model')
        else:
            wire_route(body, MODEL)
        inputs = body['input']
        users = [text(item['content']) for item in inputs if item.get('role') == 'user']
        prompt = users[-1]
        if self.mode == 'go' and prompt.startswith('Produce two session titles from this conversation slice.'):
            self.title_calls += 1
            assert self.title_calls <= 2 and not body.get('tools')
            return '{"short_title":"Archive receipt","long_title":"Archive receipt history","confidence":0.9}'

        self.turns.append(prompt)
        wire = json.dumps(inputs)
        calls = [item.get('call_id') for item in inputs if item.get('type') == 'function_call']
        if prompt == READ:
            assert users == [READ], users
            if not calls:
                assert self.turns == [READ] and self.beacon not in wire
                assert 'read_file' in {item.get('name') for item in body.get('tools', [])}
                return tool('read_file', READ_ID, READ_ARGS)
            assert calls == [READ_ID], calls
            self.read_output = self.read_pair(body)
            return READ_REPLY
        if prompt == WRITE:
            assert users == [READ, WRITE], users
            if WRITE_ID not in calls:
                assert self.turns == [READ, READ, WRITE]
                assert not self.target.exists()
                assert 'write_file' in {item.get('name') for item in body.get('tools', [])}
                return tool('write_file', WRITE_ID, self.write_args)
            assert self.turns == [READ, READ, WRITE, WRITE] and calls == [READ_ID, WRITE_ID], calls
            self.write_output = self.write_pair(body)
            assert self.target.read_text(encoding='utf-8') == self.write_args['content']
            return WRITE_REPLY

        assert prompt == PROBE, ('unexpected provider prompt', prompt)
        assert users == ([READ, WRITE, PROBE] if self.receipt_in_history else [READ, PROBE]), users
        assert calls == ([READ_ID, WRITE_ID] if self.receipt_in_history else [READ_ID]), calls
        assert self.read_pair(body) == self.read_output and READ_REPLY in wire
        if self.receipt_in_history:
            assert self.write_pair(body) == self.write_output and WRITE_REPLY in wire
        else:
            for marker in (WRITE_ID, WRITE_REPLY, self.write_args['path'], self.write_args['content'].strip()):
                assert marker not in wire, ('undone receipt in provider history', marker)
        if self.mode != 'go':
            assert not {'read_file', 'write_file'} & {entry.get('name') for entry in body.get('tools', [])}
        return self.answer

    def run(self, binary):
        with ContinuityFixture(binary, self.reply, enabled=('read_file', 'write_file'), config_extra=CONFIG) as fx:
            configure(fx)
            self.target = fx.cwd / self.write_args['path']
            beacon = fx.cwd / READ_ARGS['path']
            put(beacon, self.beacon)
            with fx.launch('--approval', 'prompt') as tty:
                if self.mode == 'go':
                    go_workspace(tty, fx)
                else:
                    enable_profile(tty, fx)
                    enable_continuity(tty, fx)
                send(tty, READ)
                tty.expect(READ_REPLY, timeout=9)
                if self.mode == 'go':
                    go_ready(tty)
                send(tty, WRITE)
                if self.mode != 'go':
                    tty.expect('Allow write_file?', timeout=6)
                    tty.expect('y/n', timeout=3)
                    assert not self.target.exists(), 'write ran before fresh consent'
                    tty.send(b'y')
                tty.expect(WRITE_REPLY, timeout=9)
                if self.mode == 'go':
                    go_ready(tty)
                else:
                    tty.expect_idle(timeout=5)
                assert self.target.read_text(encoding='utf-8') == self.write_args['content']
                send(tty, '/quit')

            sid = session_id(fx.db)
            pre = fx.posts - self.title_calls
            with fx.launch(f'--resume={sid}', '--approval', 'prompt', agent=None) as tty:
                if self.mode == 'go':
                    go_resume(tty, fx)
                else:
                    tty.expect_idle(timeout=6)
                assert fx.posts - self.title_calls == pre, 'cold resume ran inference'

                # The original read cannot run again, and replay of the write
                # would clobber this external edit, not restore conversation.
                beacon.unlink()
                sentinel = 'External fixture update: preserve this file.\n'
                put(self.target, sentinel)
                before = self.target.stat()
                send(tty, '/undo')
                if self.mode == 'previous':
                    tty.expect_idle(timeout=5)
                tty.expect(UNKNOWN if self.mode == 'previous' else UNDO, timeout=5)
                if self.mode == 'go':
                    assert WRITE in tty.screen(), 'expected the undone prompt in the Go composer'
                    tty.send(b'\x15')  # Ctrl-U: clear Go's restored prompt without submitting it.
                    tty.read(.25)
                if self.redo:
                    send(tty, '/redo')
                    if self.mode == 'previous':
                        tty.expect_idle(timeout=5)
                    tty.expect(UNKNOWN if self.mode == 'previous' else REDO, timeout=5)
                assert fx.posts - self.title_calls == pre, 'mutation ran inference'
                send(tty, '/quit')

            with fx.launch(f'--resume={sid}', '--approval', 'prompt', agent=None) as tty:
                if self.mode == 'go':
                    go_resume(tty, fx)
                else:
                    tty.expect_idle(timeout=6)
                assert fx.posts - self.title_calls == pre, 'cold resume ran inference'
                send(tty, PROBE)
                tty.expect(self.answer, timeout=9)
                if self.mode == 'go':
                    go_ready(tty)
                send(tty, '/quit')

            assert self.turns == [READ, READ, WRITE, WRITE, PROBE], self.turns
            assert fx.posts - self.title_calls == 5 and not fx._errors, (fx.posts, fx._errors)
            assert all(event['path'] == RESPONSES_PATH and event['body'] is not None
                       for event in fx.traffic if event['method'] == 'POST')
            assert self.target.read_text(encoding='utf-8') == sentinel and not beacon.exists()
            after = self.target.stat()
            assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        cli.error('binary must be an absolute path to an existing executable')
    for redo in (False, True):
        Journey(args.mode, redo).run(args.binary.resolve())
    if args.mode == 'previous':
        print('OK previous negative control: /undo and /redo were unknown; the real read and write pairs remained '
              'after both restarts, exposing the missing undo/redo rather than a successful restore.')
    else:
        consent = ('session-only workspace access' if args.mode == 'go'
                   else 'explicit profile, continuity, and write consent')
        print(f'OK {args.mode}: /undo excluded the write pair and /redo restored it; both cold probes '
              f'kept the exact earlier read pair. Original effects were neither rerun nor reversed ({consent}).')


if __name__ == '__main__':
    main()
