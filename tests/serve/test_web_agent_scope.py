#!/usr/bin/env python3
"""Real per-operation scope checks, screened tool history and process restart."""
import json
from pathlib import Path
import secrets
import subprocess
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import Fixture, SYSTEM, receipt, tool_call, tool_names
from web_agent_parity import completion, frame_stream, http, request_body
from test_web_agent_controls import events, finish, json_request, start, text_of, until_prompt


def check(binary):
    filename = 'sample-' + secrets.token_hex(6) + '.txt'
    value = 'data-' + secrets.token_hex(8)
    listing = ('list-call', 'glob', {'pattern': 'sample-*.txt'})
    search = ('search-call', 'grep', {'path': filename, 'pattern': 'data-'})

    def peer(body, index):
        assert tool_names(body) == {'glob', 'grep', 'shell'}, 'installed preference or profile limit lost'
        messages = body['messages']
        assert SYSTEM in messages[0]['content']
        if index == 0:
            assert filename not in json.dumps(messages)
            return tool_call(*listing)
        if index == 1:
            assert value not in json.dumps(messages)
            assert filename in receipt(messages, *listing)
            return tool_call(*search)
        assert index in (2, 3)
        assert filename in receipt(messages, *listing)
        assert value in receipt(messages, *search)
        if index == 3:
            assert messages[-2]['content'] == 'Search complete.'
            return 'Recovered pair.'
        return 'Search complete.'

    preferences = 'agents:\n  preferences:\n    fixture-web-agent:\n      tools_disabled: [read_file]\n'
    with Fixture(peer, enabled=('read_file', 'glob', 'grep', 'shell'), config_extra=preferences) as fx:
        target = fx.workspace / filename
        target.write_text(value + '\n')
        with fx.serve(binary) as server:
            with start(server, 'No selector override', agent='another', token=fx.token) as (_, refused):
                assert refused.status == 400 and not fx.requests
            with watch_effect(target, opens=True) as effects, start(server, 'Find sample files and search.',
                    agent=fx.agent, token=fx.token) as (_, response):
                stream = events(response)
                first = until_prompt(stream)
                sid = response.headers['X-Session-ID']
                rid = response.headers['X-Response-ID']
                route = f'/v1/sessions/{sid}/approval'
                args = dict(sid=sid, token=fx.token)
                once = dict(approval_id=first['approval_id'], response_id=rid, choice=0)
                assert 'glob' in first['body'] and fx.posts == 1 and not effects()
                assert json_request(server, 'POST', route, payload=once, **args)['status'] == 'ok'
                second = until_prompt(stream)
                assert 'grep' in second['body'] and filename in second['body']
                assert second['approval_id'] != first['approval_id'] and fx.posts == 2
                # Replaying a genuine affirmative receipt cannot release another operation.
                assert json_request(server, 'POST', route, payload=once, **args)['status'] == 'already_resolved'
                state = json_request(server, 'GET', f'/v1/responses/{rid}', **args)['recovery']
                assert state['events'][0]['payload']['approval_id'] == second['approval_id']
                assert state['resolved_interactions'][0]['request_id'] == first['approval_id']
                assert not effects() and fx.posts == 2
                once.update(approval_id=second['approval_id'])
                assert json_request(server, 'POST', route, payload=once, **args)['status'] == 'ok'
                assert text_of(finish(stream, 'response.completed')) == 'Search complete.'
                assert effects() == [0x20] and fx.posts == 3
        data, key = request_body(fx.agent, 'Check history only.', previous=rid)
        workspace = fx.workspace
        foreign = fx.root / 'other'
        foreign.mkdir()
        for directory, profile in [(workspace, False), (foreign, True)]:
            fx.workspace = directory
            with fx.serve(binary, profile=profile) as server:
                assert not json_request(server, 'GET', '/v1/sessions', token=fx.token)['sessions']
                json_request(server, 'GET', f'/v1/sessions/{sid}/state', status=404, **args)
                json_request(server, 'POST', '/v1/responses', status=404, payload=data, **args)
                assert fx.posts == 3
        fx.workspace = workspace
        with fx.serve(binary) as server, watch_effect(target, opens=True) as effects:
            state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', **args)
            assert not state['active_run'] and state['lastResponseId'] == rid
            with http(server, fx, 'POST', '/v1/responses', sid=sid, request_id=key, body=data) as response:
                assert response.headers['X-Session-ID'] == sid
                assert completion(frame_stream(response)) == 'Recovered pair.'
            assert not effects() and fx.posts == 4

        def reject(args):
            process = subprocess.run(args, cwd=fx.workspace, env=fx.env, timeout=3,
                                     stdin=subprocess.DEVNULL, capture_output=True)
            assert process.returncode != 0 and fx.token.encode() not in process.stderr

        launch = fx.argv(binary, port=39001)
        reject(launch[:-1] + [str(foreign)])
        i = launch.index('--token')
        reject(launch[:i] + launch[i+2:])
        fx.env['XDG_DATA_HOME'] = str(workspace)
        reject(launch)
        assert not (workspace / 'term-llm-blood').exists()
        fx.assert_clean()


if __name__ == '__main__':
    check(Path(sys.argv[1]))
    print('OK: separate glob/grep approvals, stale replay, profile restrictions, owner isolation and cold paired history')
