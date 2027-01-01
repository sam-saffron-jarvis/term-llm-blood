#!/usr/bin/env python3
"""Positive route comparison: background_routes.py ABS_BINARY go|previous|current.

The same parent question, pin, developer assignment and read call in each mode.
Go waits by default. The current build needs advanced consent and returns a running handle, so
the fixture follows that handle with wait_agent. This compares route selection
and reads, not equivalent launch semantics. No requests leave the fixture.
"""
import argparse
import json
from pathlib import Path
import secrets

from readers_parity import (QUESTION, READ, READ_ID, SPAWN_ID, TASK, configure, launch,
                       text, tool, wait_for)
from background_fixture import BackgroundFixture, MODEL, READERS, STARTUP_PROMPT, WORKSPACE, tool_names, wire_route
from background_parity import one_tool_pair, screen_text

PIN = 'chatgpt:gpt-6.3-astra-high'
SPAWN = dict(agent_name='developer', prompt=TASK, background=True, model=PIN, cwd=WORKSPACE)
WAIT_ID = 'collect_pinned_child'
DONE = 'Verified child route: '
REJECTED = 'Pinned launch rejected.'


def has_output(body, key):
    return any(i.get('type') == 'function_call_output' and i.get('call_id') == key for i in body['input'])


class Scenario:
    def __init__(self, mode):
        self.mode = mode
        self.nonce = 'value-' + secrets.token_hex(10)
        self.decoy = 'parent-' + secrets.token_hex(10)
        self.read = False

    def reply(self, body, _index):
        wire = json.dumps(body['input'])
        assert self.decoy not in wire
        prompt = [text(i['content']) for i in body['input'] if i.get('role') == 'user'][-1]
        if TASK in prompt:
            assert self.mode != 'previous'
            wire_route(body, PIN)
            if self.mode == 'current':
                assert tool_names(body) == READERS
            if not has_output(body, READ_ID):
                assert self.nonce not in wire
                return tool('read_file', READ_ID, READ)
            value = one_tool_pair(body, 'read_file', READ_ID, READ).strip()
            assert value == '1: ' + self.nonce and not self.read, value
            self.read = True
            return self.nonce
        assert prompt == QUESTION
        if self.mode == 'go':
            assert body['model'] == MODEL and not body['reasoning'].get('effort')
        else:
            wire_route(body, MODEL)
        if not has_output(body, SPAWN_ID):
            assert self.nonce not in wire
            return tool('spawn_agent', SPAWN_ID, SPAWN)
        output = one_tool_pair(body, 'spawn_agent', SPAWN_ID, SPAWN)
        if self.mode == 'previous':
            assert output == 'Tool error: Unknown tool argument' and not self.read, output
            return REJECTED
        receipt = json.loads(output)
        if self.mode == 'current':
            assert receipt['status'] == 'running' and receipt['model'] == PIN, receipt
            args = dict(handle=receipt['handle'], generation=receipt['generation'], wait=10)
            if not has_output(body, WAIT_ID):
                return tool('wait_agent', WAIT_ID, args)
            receipt = json.loads(one_tool_pair(body, 'wait_agent', WAIT_ID, args))
            assert receipt['handle'] == args['handle'] and receipt['generation'] == 1
        else:
            assert receipt['configured_model'] == PIN
        assert self.read and receipt['status'] == 'completed' and receipt['output'].strip() == self.nonce, receipt
        return DONE + self.nonce


def drive(exe, mode):
    case = Scenario(mode)
    extra = 'sessions: {enabled: false}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    prefs = {'developer': dict(provider='chatgpt', model=MODEL, allowed_models=[PIN, 'chatgpt:' + MODEL])}
    with BackgroundFixture(exe, case.reply, config_extra=extra, preferences=prefs) as fixture:
        configure(fixture)
        root = fixture.cwd / WORKSPACE
        root.mkdir()
        (root / READ['path']).write_text(case.nonce)
        (fixture.cwd / READ['path']).write_text(case.decoy)
        tty = launch(fixture)
        try:
            shown = wait_for(tty, 'Allow workspace access?' if mode == 'go' else STARTUP_PROMPT)
            if mode == 'go':
                assert str(fixture.cwd) in shown and 'Allow this session' in shown
            elif mode == 'current':
                assert 'a Advanced' in shown
            offset = len(tty.raw)
            tty.send({'go': '2', 'previous': 'y', 'current': 'a'}[mode])
            if mode == 'go':
                tty.drain_repaint()
            else:
                wait_for(tty, 'Type a message', offset=offset)
            assert fixture.posts == 0
            offset = len(tty.raw)
            tty.send(QUESTION + '\r')
            if mode == 'current':
                wait_for(tty, 'y/n (Esc denies)', offset=offset)
                modal = screen_text(tty).rsplit('Allow spawn_agent?', 1)[1].split('y/n (Esc denies)', 1)[0]
                args, _, scope = modal.partition('Scope:')
                assert json.loads(''.join(x[2:] for x in args.splitlines() if x.startswith('| '))) == SPAWN
                assert PIN in scope and str(root) in scope and fixture.posts == 1, scope
                tty.send('y')
            wait_for(tty, REJECTED if mode == 'previous' else DONE + case.nonce, offset=offset, timeout=40)
            tty.quit()
            assert fixture.posts == {'go': 4, 'previous': 2, 'current': 5}[mode] and not fixture._errors
        except Exception as exc:
            raise AssertionError((mode, str(exc), fixture._errors, screen_text(tty)[-900:])) from exc
        finally:
            tty.close()
    print('OK', mode, 'Astra High worker returned the fresh file value' if case.read else 'rejected before launch')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=['go', 'previous', 'current'])
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    drive(args.binary.resolve(), args.mode)
