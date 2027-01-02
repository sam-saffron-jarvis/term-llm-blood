#!/usr/bin/env python3
"""serve web --default-agent and per-session agent selection including built-in agents."""

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

from web_agent_fixture import Fixture, PLAIN_PROMPT, PLAIN_REPLY, SYSTEM, receipt, tool_call, tool_names
from test_web_agent_controls import events, finish, json_request, request, start, text_of


def launch_unpinned(fx, binary, extra_flags, *, auth=False):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = '/chat'
    args = [
        str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
        '--base-path', base, '--no-search',
        *(('--auth', 'bearer', '--token', fx.token) if auth else ('--no-auth',)),
        *extra_flags,
    ]
    log_path = fx.root / f'serve-unpinned-{port}.log'
    log_file = log_path.open('wb')
    proc = subprocess.Popen(args, cwd=fx.workspace, env=fx.env,
                            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.025)
    assert proc.poll() is None, (
        'unpinned serve startup failed', proc.returncode,
        log_path.read_text(errors='replace')[-1500:],
    )
    origin = f'http://127.0.0.1:{port}'
    return proc, log_file, SimpleNamespace(port=port, origin=origin, base=base, url=origin + base, token=fx.token if auth else '')


def stop_proc(proc, log_file):
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    finally:
        log_file.close()


def check_invalid_default_agent(binary):
    with Fixture() as fx:
        proc = subprocess.run(
            [str(binary), 'serve', 'web', '--no-auth', '--default-agent', 'definitely-not-an-agent'],
            cwd=fx.workspace, env=fx.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )
        assert proc.returncode != 0 and b'not an available agent' in (proc.stdout + proc.stderr), proc

        # web.default_agent in config.yaml is overridden by --default-agent=""
        cfg = fx.config.read_text(encoding='utf-8') + 'web:\n  default_agent: developer\n'
        fx.config.write_text(cfg, encoding='utf-8')
        proc, log_file, server = launch_unpinned(fx, binary, [])
        try:
            with request(server, 'GET', '/') as (_, resp):
                assert b'TERM_LLM_DEFAULT_AGENT="developer"' in resp.read()
        finally:
            stop_proc(proc, log_file)
        proc, log_file, server = launch_unpinned(fx, binary, ['--default-agent='])
        try:
            with request(server, 'GET', '/') as (_, resp):
                html = resp.read().decode('utf-8')
            assert 'TERM_LLM_DEFAULT_AGENT=""' in html, html
            assert '"developer"' in html, html
        finally:
            stop_proc(proc, log_file)


def check_per_session_agents_and_builtins(binary):
    dev_file = 'dev-edited-' + secrets.token_hex(4) + '.txt'
    dev_val = 'dev-' + secrets.token_hex(6)

    def peer(body, index):
        messages = body['messages']
        names = tool_names(body)
        if index == 0:
            # Session 1: built-in developer agent!
            assert {'read_file', 'write_file', 'edit_file', 'glob', 'grep', 'shell'}.issubset(names), names
            assert 'developer' in messages[0]['content'].lower() or 'software' in messages[0]['content'].lower(), messages[0]['content'][:200]
            return tool_call('d1', 'write_file', {'path': dev_file, 'content': dev_val + '\n'})
        if index == 1:
            receipt(messages, 'd1', 'write_file', {'path': dev_file, 'content': dev_val + '\n'})
            return f'Developer wrote {dev_file}.'
        if index == 2:
            # Session 1 continuation: still built-in developer agent!
            assert {'read_file', 'write_file', 'edit_file', 'glob', 'grep', 'shell'}.issubset(names), names
            return f'Developer continued {dev_val}.'
        if index == 3:
            # Session 2: user-installed fixture-web-agent!
            assert names == {'read_file'}, names
            assert SYSTEM in messages[0]['content']
            return 'User agent replied.'
        if index == 4:
            # Session 3: plain Chat (no agent, no tools)!
            assert not names, names
            return PLAIN_REPLY
        raise AssertionError(('unexpected request index', index))

    with Fixture(peer, enabled=('read_file',)) as fx:
        proc, log_file, server = launch_unpinned(fx, binary, ['--default-agent', 'developer', '--yolo'])
        try:
            # Bootstrap globals advertise default_agent and selectable agents (including built-ins & user agent).
            with request(server, 'GET', '/') as (_, resp):
                html = resp.read().decode('utf-8')
            assert 'TERM_LLM_DEFAULT_AGENT="developer"' in html, html
            assert '"developer"' in html and f'"{fx.agent}"' in html, html

            # /v1/agents catalog lists both built-in developer and user fixture-web-agent.
            catalog = json_request(server, 'GET', '/v1/agents')
            by_name = {entry['name']: entry for entry in catalog['agents']}
            assert by_name['developer']['source'] == 'builtin', by_name['developer']
            assert by_name[fx.agent]['source'] == 'user', by_name[fx.agent]
            assert 'developer' in catalog['selectable'] and fx.agent in catalog['selectable']
            assert catalog['approval_actions']['developer'] is True
            assert catalog['approval_actions'][''] is False

            # Unknown agent is rejected with 400.
            with start(server, 'Hello', agent='no-such-agent') as (_, bad):
                assert bad.status == 400, bad.status

            # Session 1: built-in developer writes a file, then continues in same session.
            with start(server, f'Create {dev_file}.', agent='developer') as (_, resp):
                dev_sid = resp.headers['X-Session-ID']
                dev_rid = resp.headers['X-Response-ID']
                done1 = finish(events(resp), 'response.completed')
            assert text_of(done1) == f'Developer wrote {dev_file}.'
            assert (fx.workspace / dev_file).read_text(encoding='utf-8').strip() == dev_val

            # Switching to a different agent on existing Session 1 is rejected with 409.
            with request(server, 'POST', '/v1/responses', sid=dev_sid, payload={
                'stream': True, 'agent': fx.agent, 'previous_response_id': dev_rid,
                'client_message_id': 'bad-switch',
                'input': [{'type': 'message', 'role': 'user', 'content': 'Switch', 'client_message_id': 'bad-switch'}],
            }) as (_, mismatch):
                assert mismatch.status == 409, mismatch.status

            # Continue Session 1 cleanly (omitting agent or repeating 'developer').
            with request(server, 'POST', '/v1/responses', sid=dev_sid, payload={
                'stream': True, 'agent': 'developer', 'previous_response_id': dev_rid,
                'client_message_id': 'dev-cont',
                'input': [{'type': 'message', 'role': 'user', 'content': 'Continue', 'client_message_id': 'dev-cont'}],
            }) as (_, resp):
                done1b = finish(events(resp), 'response.completed')
            assert text_of(done1b) == f'Developer continued {dev_val}.'

            # Session 2: user-installed agent on the same server!
            with start(server, 'User agent turn.', agent=fx.agent) as (_, resp):
                user_sid = resp.headers['X-Session-ID']
                done2 = finish(events(resp), 'response.completed')
            assert user_sid != dev_sid and text_of(done2) == 'User agent replied.'

            # Session 3: plain Chat on the same server!
            with start(server, PLAIN_PROMPT, agent='') as (_, resp):
                plain_sid = resp.headers['X-Session-ID']
                done3 = finish(events(resp), 'response.completed')
            assert plain_sid not in (dev_sid, user_sid) and text_of(done3) == PLAIN_REPLY

            # /v1/sessions lists all 3 sessions with their respective agent names!
            listed = json_request(server, 'GET', '/v1/sessions')['sessions']
            agents_by_sid = {row['id']: row.get('agent', '') for row in listed}
            assert agents_by_sid[dev_sid] == 'developer', agents_by_sid
            assert agents_by_sid[user_sid] == fx.agent, agents_by_sid
            assert agents_by_sid[plain_sid] == '', agents_by_sid
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def continue_session(server, sid, previous, key):
    return request(server, 'POST', '/v1/responses', sid=sid, payload={
        'stream': True, 'agent': 'developer', 'previous_response_id': previous, 'client_message_id': key,
        'input': [{'type': 'message', 'role': 'user', 'content': 'Go on', 'client_message_id': key}],
    })


def check_refused_continuations(binary):
    """A session is not continued in another folder, or after losing its tool steps."""
    with Fixture(lambda _body, _index: 'Hello.') as fx:
        original = fx.workspace
        proc, log_file, server = launch_unpinned(fx, binary, ['--yolo'])
        try:
            with start(server, 'Hi', agent='developer') as (_, resp):
                sid, rid = resp.headers['X-Session-ID'], resp.headers['X-Response-ID']
                finish(events(resp), 'response.completed')
        finally:
            stop_proc(proc, log_file)

        fx.workspace = fx.root / 'elsewhere'
        fx.workspace.mkdir()
        proc, log_file, server = launch_unpinned(fx, binary, ['--yolo'])
        try:
            with continue_session(server, sid, rid, 'moved') as (_, resp):
                assert resp.status == 409, resp.status
        finally:
            stop_proc(proc, log_file)
        assert fx.posts == 1, 'a refused turn reached the model'

        fx.workspace = original
        with closing(sqlite3.connect(next(fx.root.rglob('sessions.db')))) as db, db:
            assert db.execute("DELETE FROM metadata WHERE key LIKE 'blood.web.rounds.%'").rowcount == 1
        proc, log_file, server = launch_unpinned(fx, binary, ['--yolo'])
        try:
            state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid)
            assert state, state
            with continue_session(server, sid, rid, 'incomplete') as (_, resp):
                assert resp.status == 409 and b'tool steps' in resp.read(), resp.status
        finally:
            stop_proc(proc, log_file)
        assert fx.posts == 1, 'a refused turn reached the model'


if __name__ == '__main__':
    bin_path = Path(sys.argv[1])
    check_invalid_default_agent(bin_path)
    check_per_session_agents_and_builtins(bin_path)
    check_refused_continuations(bin_path)
    print('OK: serve web --default-agent, built-in agents, and per-session agent selection')
