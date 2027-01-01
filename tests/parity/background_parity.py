#!/usr/bin/env python3
"""Offline background team differential: background_parity.py ABS_BINARY [current|previous|go].

Every mode sends the same PTY questions, profile, and Responses swarm_run
arguments. Startup consent keys differ because the applications' offers do.
Go and the previous build are controls for this exact call, not tests of all Go delegation.
"""

import argparse
import json
from pathlib import Path
import re
import threading

from readers_fixture import Evidence
from readers_parity import configure, launch, tool, visible, wait_for, ROWS, COLS, text
from background_fixture import BackgroundFixture, MODEL, READERS, RESPONSES_PATH, WORKSPACE, wire_route
from chat_session_fixture import Screen
from teams_fixture import STARTUP_PROMPT, result, tool_names
from profile_tools_fixture import SYSTEM

PINS = ('chatgpt:gpt-6.2-sol-low', 'chatgpt:gpt-6.3-astra-high')
PROMPTS = ('Read the left route beacon.', 'Read the right route beacon.')
START = 'Launch two background readers on their separately pinned routes.'
NEXT = 'Answer this independent question while the background readers are held.'
STARTED = 'Team launch was processed.'
ANSWER = 'This is the independent parent answer.'
WOKE = 'Both verified route beacons arrived in the team completion.'
BOARD = {'board_read', 'board_post'}
CALL_ID = 'parity_team'
ARGS = dict(background=True, wake=True, cwd=WORKSPACE, agents=[
    dict(agent='developer', prompt=prompt, model=pin) for prompt, pin in zip(PROMPTS, PINS)
])
REJECTIONS = {
    'go': 'Error: tool not registered: swarm_run',
    'previous': 'Tool error: swarm_run requires exactly an agents array of {agent, prompt} objects',
}


def one_tool_pair(body, name, call_id, args):
    call, output = [item for item in body['input'] if item.get('call_id') == call_id]
    assert call['type'] == 'function_call' and call['name'] == name, call
    assert json.loads(call['arguments']) == args, call
    assert output['type'] == 'function_call_output', output
    return result(body, call_id)


def screen_text(tty):
    screen = Screen(ROWS, COLS)
    screen.feed(tty.raw.decode('utf-8', 'replace'))
    return screen.text()


class Journey:
    def __init__(self, mode):
        self.mode = mode
        self.proofs = [Evidence.make(label) for label in ('left', 'right')]
        self.release = threading.Event()
        self.woke = False
        self.notice = None

    def worker(self, body, prompt, users):
        assert self.mode == 'current', 'baseline unexpectedly started a worker'
        assert users == [prompt], users
        index = PROMPTS.index(prompt)
        proof = self.proofs[index]
        wire_route(body, PINS[index])
        assert tool_names(body) == READERS | BOARD, body.get('tools')
        wire = json.dumps(body['input'])
        other = self.proofs[1 - index]
        assert other.read_nonce not in wire and other.decoy_nonce not in wire
        key, name, args = proof.read_call
        if not any(item.get('type') == 'function_call_output' and item.get('call_id') == key
                   for item in body['input']):
            assert proof.read_nonce not in wire, 'fixture evidence leaked before native read'
            assert self.release.wait(18), 'parent did not answer while workers were held'
            return tool(name, key, args)
        actual = one_tool_pair(body, name, key, args)
        assert actual == f'2: read-proof {proof.read_nonce}', actual
        return 'Verified beacon: ' + actual.split()[-1]

    def reply(self, body, _index):
        users = [text(item['content']) for item in body['input'] if item.get('role') == 'user']
        prompt = users[-1]
        if prompt in PROMPTS:
            return self.worker(body, prompt, users)
        assert users == ([START] if prompt == START else [START, NEXT]), users
        if self.mode == 'go':
            assert (body['model'], body['reasoning'].get('effort'), body['stream']) == (
                MODEL, None, True), (body['model'], body.get('reasoning'))
        else:
            wire_route(body, MODEL)
        assert SYSTEM in json.dumps(body), 'installed parent profile missing'
        declared = {entry['name']: entry for entry in body['tools'] if entry['type'] == 'function'}
        assert 'spawn_agent' in declared
        if self.mode == 'go':
            assert 'swarm_run' not in declared, 'Go unexpectedly offers native swarm_run'
        else:
            fields = declared['swarm_run']['parameters']['properties']
            assert {'agents', 'build', 'cwd'} <= fields.keys(), fields
            members = fields['agents']['items']['properties']
            advanced = self.mode == 'current'
            assert ('background' in fields) == ('wake' in fields) == ('model' in members) == advanced
        if prompt == START and not any(item.get('type') == 'function_call_output'
                                       and item.get('call_id') == CALL_ID for item in body['input']):
            return tool('swarm_run', CALL_ID, ARGS)

        if prompt == NEXT and not self.release.is_set():
            wire = json.dumps(body['input'])
            assert all(proof.read_nonce not in wire for proof in self.proofs)
            return ANSWER

        output = one_tool_pair(body, 'swarm_run', CALL_ID, ARGS)
        if self.mode == 'current':
            receipt = json.loads(output)
            handle, generation = receipt['handle'], receipt['generation']
            assert re.fullmatch(r'team-[1-9]\d*', handle), receipt
            assert type(generation) is int and generation == 1, receipt
            assert receipt['status'] == 'running', receipt
            assert [(row['id'], row['model']) for row in receipt['members']] == list(zip(('w01', 'w02'), PINS))
            self.notice = f'Background {handle} (generation {generation}) completed.'
        else:
            assert output == REJECTIONS[self.mode], ('unexpected baseline tool result', output)
        if prompt == START:
            return STARTED

        assert self.mode == 'current' and not self.woke, 'unexpected or duplicate automatic continuation'
        notes = [i for i, item in enumerate(body['input'])
                 if item.get('role') == 'developer' and self.notice in text(item['content'])]
        note_index, = notes
        data = text(body['input'][note_index + 1]['content'])
        assert body['input'][note_index + 1]['role'] == 'assistant'
        assert all('Verified beacon: ' + proof.read_nonce in data for proof in self.proofs), data
        assert all(proof.read_nonce not in json.dumps(item) for item in body['input']
                   if item.get('role') == 'developer' for proof in self.proofs)
        self.woke = True
        return WOKE


def drive(binary, mode):
    scenario = Journey(mode)
    extra = 'sessions: {enabled: false}\nlifecycle: {enabled: false}\nauto_compact: false\n'
    prefs = {'developer': dict(provider='chatgpt', model=MODEL, allowed_models=list(PINS))}
    with BackgroundFixture(binary, scenario.reply, config_extra=extra, preferences=prefs) as fixture:
        configure(fixture)
        for proof in scenario.proofs:
            proof.install(fixture.cwd)
        tty = launch(fixture)
        try:
            shown = wait_for(tty, 'Allow workspace access?' if mode == 'go' else STARTUP_PROMPT)
            assert fixture.posts == 0, 'inference before startup consent'
            if mode == 'go':
                assert 'Allow this session' in shown and str(fixture.cwd) in shown
            else:
                assert 'swarm_run' in shown and ('a Advanced' in shown) == (mode == 'current')
            offset = len(tty.raw)
            tty.send({'go': '2', 'previous': 'y', 'current': 'a'}[mode])
            if mode == 'go':
                tty.drain_repaint()
            else:
                wait_for(tty, 'Type a message', offset=offset)
            assert fixture.posts == 0, 'inference on startup consent alone'
            offset = len(tty.raw)
            tty.send(START + '\r')
            if mode == 'current':
                wait_for(tty, 'y/n (Esc denies)', offset=offset)
                modal = screen_text(tty).rsplit('Allow swarm_run?', 1)[1].split('y/n (Esc denies)', 1)[0]
                arguments, separator, scope = modal.partition('Scope:')
                assert separator and 'Arguments:' in arguments
                assert json.loads(''.join(line[2:] for line in arguments.splitlines() if line.startswith('| '))) == ARGS
                assert all(value in scope for value in (
                    str(fixture.cwd / WORKSPACE), *PINS, *READERS, *BOARD,
                    'Read-only workspace', 'automatic parent continuation when idle',
                )), scope
                assert scope.index(PINS[0]) < scope.index(PINS[1]), scope
                assert fixture.posts == 1, 'worker POST before launch consent'
                tty.send('y')
            shown = wait_for(tty, STARTED, offset=offset)
            if mode == 'current':
                assert fixture.wait_for_active(2, timeout=5), 'workers did not overlap behind reply gate'
            else:
                assert 'Allow swarm_run?' not in shown, 'unsupported launch reached consent'
            offset = len(tty.raw)
            tty.send(NEXT + '\r')
            wait_for(tty, ANSWER, offset=offset)
            if mode == 'current':
                assert fixture.posts == 5 and fixture.active == 2, 'workers not held through parent answer'
                offset = len(tty.raw)
                scenario.release.set()
                wait_for(tty, WOKE, offset=offset, timeout=12)
                assert scenario.woke and screen_text(tty).count(scenario.notice) == 1
                tty.pump(.4)  # Give the idle editor another delivery cycle.
            count = 8 if mode == 'current' else 3
            assert fixture.posts == len(fixture.requests) == count, fixture.posts
            tty.quit()
            assert fixture.posts == count, 'extra request after completion or on quit'
            assert all(entry['path'] == RESPONSES_PATH and entry['body'] is not None
                       for entry in fixture.traffic if entry['method'] == 'POST')
            assert not fixture._errors, fixture._errors
        except AssertionError as exc:
            raise AssertionError((mode, str(exc), fixture.posts, fixture._errors, visible(tty)[-2000:])) from exc
        finally:
            scenario.release.set()
            tty.close()

    if mode == 'current':
        print(f'OK current: approved team generation 1; {PINS[0]}, {PINS[1]} on wire; two live '
              f'workers during second parent answer; both native reads delivered in one idle wake ({count} POSTs)')
    else:
        advertised = 'no swarm_run schema' if mode == 'go' else 'foreground swarm_run schema only'
        parent_route = f'{MODEL}/unspecified effort' if mode == 'go' else 'gpt-6.2-sol/medium'
        print(f'OK {mode}: {advertised}; {REJECTIONS[mode]!r}; no launch approval, worker, '
              f'or auto-wake; second parent answer still works ({count} parent POSTs, {parent_route})')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'), nargs='?', default='current')
    args = cli.parse_args()
    if not __debug__:
        cli.error('run with assertions enabled')
    if not args.binary.is_absolute() or not args.binary.is_file():
        cli.error('binary must be an absolute path to an existing executable')
    drive(args.binary, args.mode)
