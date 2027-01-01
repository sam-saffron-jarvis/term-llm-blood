#!/usr/bin/env python3
"""Assert background consent and per-assignment ChatGPT pins on the actual wire."""

import json
from pathlib import Path
import re
import sys
import threading

from readers_fixture import Evidence
from background_fixture import (BackgroundFixture, MODEL, READERS, RESPONSES_PATH, WORKSPACE,
                        approve_route, calls, has_result, last_user, opt_in, replay,
                        tool_names, wire_route)


SOL = 'chatgpt:gpt-6.2-sol-low'
ASTRA = 'chatgpt:gpt-6.3-astra-high'
QUESTION = 'Read each synthetic route marker through its approved assignment.'
DONE = 'The synthetic route checks are complete.'
PROMPTS = ('Read the left synthetic marker.', 'Read the right synthetic marker.')
PINS = (SOL, ASTRA)
BOARD = {'board_read', 'board_post'}
ROSTER = dict(cwd=WORKSPACE, background=True, agents=[
    dict(agent='developer', prompt=prompt, model=pin) for prompt, pin in zip(PROMPTS, PINS)])
LAUNCH = ('route-team', 'swarm_run', ROSTER)
MODAL = 'Allow swarm_run?'


def options(body, name):
    schema, = (tool['parameters'] for tool in body['tools'] if tool['name'] == name)
    return schema['properties']


def route_schema(body, *, advanced=True):
    fields = options(body, 'swarm_run')
    members = fields['agents']['items']['properties']
    assert ('background' in fields) == advanced, fields
    assert ('model' in members) == advanced, members
    assert 'build' in fields and 'cwd' in fields, fields


def finish(tty):
    tty.expect(DONE, timeout=7)
    tty.expect_idle(timeout=4)
    tty.send(b'/quit\r')


def send_question(tty, fx, *, decision=b'a'):
    opt_in(tty, fx, decision=decision)
    tty.send((QUESTION + '\r').encode())


def assert_traffic(fx, *, workers):
    seen = [entry for entry in fx.traffic if entry['method'] == 'POST']
    assert all(entry['path'] == RESPONSES_PATH and entry['body'] is not None for entry in seen), seen
    worker_posts = [entry['body'] for entry in seen if last_user(entry['body']) != QUESTION]
    assert len(worker_posts) == workers, worker_posts
    return worker_posts


def approved_routes(binary):
    proofs = [Evidence.make(label) for label in ('left', 'right')]
    admitted = threading.Event()

    def reply(body, _index):
        prompt = last_user(body)
        if prompt != QUESTION:
            index = PROMPTS.index(prompt)
            wire_route(body, PINS[index])
            assert tool_names(body) == READERS | BOARD, tool_names(body)
            proof = proofs[index]
            if not has_result(body, proof.read_call):
                # Hold the worker's provider response until the parent receives
                # its live handle. It cannot return worker text as a fake receipt.
                assert admitted.wait(7), 'parent never got the team handle'
                return calls(proof.read_call)
            return 'Route marker read: ' + proof.check_read(body)

        wire_route(body, MODEL)
        route_schema(body)
        if not has_result(body, LAUNCH):
            return calls(LAUNCH)
        receipt = json.loads(replay(body, LAUNCH))
        assert receipt['status'] == 'running' and receipt['generation'] > 0, receipt
        assert re.fullmatch(r'team-[1-9]\d*', receipt['handle']), receipt
        assert [row['model'] for row in receipt['members']] == list(PINS), receipt
        admitted.set()
        return DONE

    preferences = {'developer': {'allowed_models': list(PINS)}}
    with BackgroundFixture(binary, reply, preferences=preferences) as fx:
        for proof in proofs:
            proof.install(fx.cwd)
        with fx.launch('--approval=auto', rows=42, cols=180) as tty:
            send_question(tty, fx)
            approve_route(tty, fx, 'swarm_run', ROSTER, 1, ordered=PINS,
                          contains=(WORKSPACE, *sorted(READERS | BOARD)))
            fx.wait_posts(6, timeout=9)
            finish(tty)
        assert fx.posts == 6, fx.posts
        wires = assert_traffic(fx, workers=4)
        for prompt, proof in zip(PROMPTS, proofs):
            assert sum(last_user(body) == prompt for body in wires) == 2, wires
            assert sum(has_result(body, proof.read_call) for body in wires) == 1, wires


def rejected_routes(binary, attempts, *, decision=b'a', deny_modal=False, **fixture_options):
    def reply(body, index):
        wire_route(body, MODEL)
        assert last_user(body) == QUESTION, 'a rejected route reached a worker'
        route_schema(body, advanced=decision == b'a')
        if index:
            response = replay(body, attempts[index - 1])
            if deny_modal:
                assert response == 'Tool call denied by user', response
            else:
                assert response.startswith('Tool error:'), response
        if index == len(attempts):
            return DONE
        return calls(attempts[index])

    with BackgroundFixture(binary, reply, **fixture_options) as fx:
        (fx.cwd / WORKSPACE).mkdir()
        with fx.launch('--approval=auto', rows=42, cols=180) as tty:
            send_question(tty, fx, decision=decision)
            if deny_modal:
                approve_route(tty, fx, 'swarm_run', ROSTER, 1, ordered=PINS, decision=b'n')
            finish(tty)
            if not deny_modal:
                assert MODAL not in tty.frame.visible_history(), 'invalid plan reached consent'
        assert fx.posts == len(attempts) + 1, fx.posts
        assert_traffic(fx, workers=0)


def main(binary):
    approved_routes(binary)
    rejected_routes(binary, [LAUNCH], deny_modal=True)
    # The second rejected assignment must prevent even the first, valid
    # assignment from launching. Provider and persona constraints are tested
    # separately so a failure in either cannot mask a regression in the other.
    rejected_routes(binary, [LAUNCH], allowed_models=('gpt-6.2-sol',))
    rejected_routes(binary, [LAUNCH], preferences={'developer': {'allowed_models': [SOL]}})
    # Genuine Sol does not support max; this must not become an opaque model ID
    # or fall back to the session's default effort even if the provider lists it.
    invalid = 'chatgpt:gpt-6.2-sol-max'
    invalid_roster = dict(ROSTER, agents=[ROSTER['agents'][0], dict(ROSTER['agents'][1], model=invalid)])
    rejected_routes(binary, [('unsupported-effort', 'swarm_run', invalid_roster)],
                    allowed_models=('gpt-6.2-sol', invalid.removeprefix('chatgpt:')))
    other_provider = dict(ROSTER, agents=[
        ROSTER['agents'][0], dict(ROSTER['agents'][1], model='ollama:fixture-alternate:9b')])
    rejected_routes(binary, [('foreign-provider', 'swarm_run', other_provider)])
    rejected_routes(binary, [LAUNCH], decision=b'y')
    legacy = {key: value for key, value in ROSTER.items() if key != 'background'}
    rejected_routes(binary, [('legacy-override', 'swarm_run', legacy)])


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_background_routes.py /absolute/path/to/term-llm')
    main(sys.argv[1])
