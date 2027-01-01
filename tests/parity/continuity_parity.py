#!/usr/bin/env python3
"""Offline compact/restart differential: continuity_parity.py ABS_BINARY go|previous|current.

Same task, installed profile and Responses fixture on every executable. Go
uses a soft-compaction inference and an ephemeral workspace grant;
the current build opts in to local continuity and separately approves the actual write.
The previous build is expected to keep visible dialogue but not durable tool context.
"""

import argparse
import json
import os
from pathlib import Path
import secrets
import sqlite3

from readers_parity import configure, text, tool
from background_fixture import wire_route
from background_parity import one_tool_pair
from continuity_fixture import (ContinuityFixture, DEFAULT_MODEL, MODEL, SYSTEM, enable_continuity,
                         enable_profile, put, send)
from swarm_fixture import RESPONSES_PATH

GOAL = 'Our Mayfly Archive goal: export the green inventory, but never publish it.'
OLD_FILLER = 'Walk sample export rows from shelf {}, count bins, and compare dry-run reports. '
OLD = tuple(f'Review inventory shelf {i}.' for i in range(1, 11))
WRITE = 'Create the local dry-run receipt. Do not publish anything.'
READ = 'Read the approved inventory beacon; acknowledge without quoting its value.'
FOLLOW = 'Continue Mayfly Archive: give the exact beacon from the earlier read without calling any tool.'
WRITE_REPLY = 'Local dry-run receipt stored.'
READ_REPLY = 'Inventory beacon inspected without quoting it.'
MISSING = 'Saved dialogue is available but the exact beacon is not.'
VERIFIED = 'Recovered inventory beacon: '
WRITE_ID, READ_ID = 'mayfly_write', 'mayfly_read'
WRITE_ARGS = {'path': 'dry-run-receipt.txt', 'content': 'Mayfly fixture: no publication.\n'}
READ_ARGS = {'path': 'inventory-beacon.txt'}


def completed(body, ident):
    return any(item.get('type') == 'function_call_output' and item.get('call_id') == ident
               for item in body['input'])


def exact_read(body):
    output = one_tool_pair(body, 'read_file', READ_ID, READ_ARGS)
    return text(output).strip().removeprefix('1: ')


def session_id(db):
    with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as con:
        names = {name for name, in con.execute('SELECT name FROM sqlite_schema WHERE type = \'table\'')}
        table = 'blood_sessions' if 'blood_sessions' in names else 'sessions'
        only, = con.execute(f'SELECT id FROM {table}').fetchall()
    return only[0]


class Case:
    def __init__(self, mode):
        self.mode = mode
        self.nonce = 'mayfly-' + secrets.token_hex(10)
        self.summary_calls = 0
        self.title_calls = 0
        self.read_bytes = 0
        self.follow_bytes = 0
        self.verified = False
        self.write_calls = 0
        self.read_calls = 0
        self.fx = None

    def request_bytes(self, index):
        return int(self.fx.headers[index]['content-length'])

    def reply(self, body, index):
        wire = json.dumps(body)
        users = [text(item['content']) for item in body['input'] if item.get('role') == 'user']
        prompt = users[-1]
        if self.mode == 'go':
            assert body['model'] == MODEL and body['stream'] is True, (body['model'], body.get('stream'))
        else:
            wire_route(body, DEFAULT_MODEL if self.mode == 'previous' and prompt == FOLLOW else MODEL)
        if self.mode == 'go' and prompt.startswith('Produce two session titles from this conversation slice.'):
            self.title_calls += 1
            assert self.title_calls == 1 and not body.get('tools')
            return '{"short_title":"Mayfly Archive","long_title":"Mayfly Archive green inventory dry run","confidence":0.9}'
        if prompt == FOLLOW:
            self.follow_bytes = self.request_bytes(index)
            assert 'export the green inventory, but never publish it' in wire, 'original goal lost'
            assert WRITE in users and READ in users and READ_REPLY in wire, 'recent exact dialogue lost'
            if self.mode == 'previous':
                assert OLD_FILLER.format(1) * 5 in wire, 'baseline unexpectedly compacted the old dialogue'
                assert SYSTEM not in wire, 'baseline unexpectedly rebound the installed profile'
                assert not completed(body, READ_ID) and self.nonce not in wire, 'baseline has durable read context'
                return MISSING
            assert SYSTEM in wire, 'installed instructions not rebound'
            assert exact_read(body) == self.nonce, 'missing or incorrect structured read evidence'
            pair = [item for item in body['input'] if item.get('call_id') == WRITE_ID]
            assert [item['type'] for item in pair] == ['function_call', 'function_call_output'], pair
            assert pair[0]['name'] == 'write_file' and json.loads(pair[0]['arguments'])['path'] == WRITE_ARGS['path']
            if self.mode == 'current':
                offered = {item.get('name') for item in body.get('tools', [])}
                assert not {'read_file', 'write_file'} & offered, 'prior grants carried into restart'
            assert OLD_FILLER.format(1) * 5 not in wire, 'raw early bulk survived compaction'
            assert self.follow_bytes * 2 < self.read_bytes, (self.follow_bytes, self.read_bytes)
            self.verified = True
            return VERIFIED + exact_read(body)
        assert SYSTEM in wire, ('installed instructions missing before restart', prompt[:500], body.keys())
        if prompt == GOAL:
            return 'I will keep the archive dry-run local.'
        if prompt in OLD:
            shelf = OLD.index(prompt) + 1
            return OLD_FILLER.format(shelf) * 34 + f'Inventory shelf {shelf} checked.'
        if prompt == WRITE:
            if not completed(body, WRITE_ID):
                self.write_calls += 1
                assert self.write_calls == 1 and not self.target.exists(), 'unexpected second write call'
                return tool('write_file', WRITE_ID, WRITE_ARGS)
            output = text(one_tool_pair(body, 'write_file', WRITE_ID, WRITE_ARGS))
            assert self.target.read_text(encoding='utf-8') == WRITE_ARGS['content'], output
            return WRITE_REPLY
        if prompt == READ:
            if not completed(body, READ_ID):
                self.read_calls += 1
                assert self.read_calls == 1 and self.nonce not in wire, 'read evidence leaked before tool ran'
                return tool('read_file', READ_ID, READ_ARGS)
            assert exact_read(body) == self.nonce, repr(exact_read(body))
            self.read_bytes = self.request_bytes(index)
            return READ_REPLY
        assert self.mode == 'go' and 'compact continuation brief' in prompt, ('unexpected inference', prompt)
        self.summary_calls += 1
        assert self.summary_calls == 1 and GOAL in wire
        # Go can reuse the full prefix, including recent evidence. The brief
        # never copies that evidence: only the exact structured pair may carry it.
        return 'Prior task: ' + GOAL + ' Older dry-run shelf reviews are finished.'


def go_workspace(tty, fixture):
    tty.expect('Allow workspace access?', timeout=7)
    screen = tty.screen()
    assert 'Allow this session' in screen and str(fixture.cwd) in screen, screen
    tty.send(b'2')
    tty.read(.25)


def exchange(tty, user, reply):
    send(tty, user)
    tty.expect(reply, timeout=7)


def drive(binary, mode):
    case = Case(mode)
    config = 'sessions: {enabled: true}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    with ContinuityFixture(binary, case.reply, enabled=('read_file', 'write_file'), config_extra=config) as fx:
        configure(fx)
        case.fx = fx
        case.target = fx.cwd / WRITE_ARGS['path']
        beacon = fx.cwd / READ_ARGS['path']
        put(beacon, case.nonce)
        with fx.launch('--approval', 'prompt') as tty:
            if mode == 'go':
                go_workspace(tty, fx)
            else:
                enable_profile(tty, fx)
                if mode == 'current':
                    enable_continuity(tty, fx)
                    tty.expect('Continuity on; waiting for the first saved exchange.', timeout=6)
            assert fx.posts == 0
            exchange(tty, GOAL, 'I will keep the archive dry-run local.')
            for i, prompt in enumerate(OLD, 1):
                exchange(tty, prompt, f'Inventory shelf {i} checked.')
            send(tty, WRITE)
            if mode != 'go':
                tty.expect('Allow write_file?', timeout=6)
                tty.expect('y/n', timeout=3)
                assert WRITE_ARGS['path'] in tty.screen() and not case.target.exists()
                tty.send(b'y')
            tty.expect(WRITE_REPLY, timeout=7)
            exchange(tty, READ, READ_REPLY)
            pre = fx.posts
            assert case.write_calls == case.read_calls == 1
            send(tty, '/compact')
            if mode == 'go':
                tty.expect('Conversation compacted.', timeout=9)
                assert fx.posts == pre + 1 and case.summary_calls == 1
            elif mode == 'previous':
                tty.expect('Unknown command', timeout=6)
                assert fx.posts == pre
            else:
                tty.expect('Compacted working context; local transcript unchanged.', timeout=7)
                assert fx.posts == pre, '/compact must be local in the current build'
            send(tty, '/quit')

        # No process can get the original read value from disk now. A replayed
        # write would replace the post-quit sentinel; even an identical rewrite
        # would modify the inode or mtime. Inference cannot supply a fresh call.
        sid = session_id(fx.db)
        beacon.unlink()
        sentinel = 'Post-quit receipt: leave this file alone.\n'
        put(case.target, sentinel)
        before = case.target.stat()
        pre = fx.posts
        with fx.launch(f'--resume={sid}', '--approval', 'prompt', agent=None) as tty:
            if mode == 'go':
                go_workspace(tty, fx)
            else:
                tty.expect_idle(timeout=6)
            assert fx.posts == pre, 'inference on startup'
            exchange(tty, FOLLOW, MISSING if mode == 'previous' else VERIFIED + case.nonce)
            send(tty, '/quit')
        assert case.verified == (mode != 'previous')
        assert case.target.read_text(encoding='utf-8') == sentinel
        after = case.target.stat()
        assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
        assert not beacon.exists()
        assert case.write_calls == case.read_calls == 1 and fx.posts == pre + 1
        assert not fx._errors, fx._errors
        assert all(event['path'] == RESPONSES_PATH and event['body'] is not None
                   for event in fx.traffic if event['method'] == 'POST')

    if mode == 'previous':
        print('OK previous control: actual write/read succeeded; /compact was unknown; '
              'cold resume fell back to the default route and retained dialogue only, not read evidence.')
    else:
        variant = ('provider brief; ephemeral workspace consent' if mode == 'go' else
                   'local summary; explicit continuity plus separate write consent')
        print(f'OK {mode}: original goal and paired evidence survived compaction and cold resume; '
              f'no action replay; request {case.read_bytes} -> {case.follow_bytes} bytes ({variant}).')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        cli.error('binary must be an absolute path to an existing executable')
    drive(args.binary.resolve(), args.mode)
