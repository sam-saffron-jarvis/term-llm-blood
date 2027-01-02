#!/usr/bin/env python3
"""Verify web turns persist each message incrementally as it happens, matching Go.

Runs on both Blood and Go (bin/term-llm-go):
1. Multi-round tool turn saves user, assistant(tool_call), tool, assistant(final) in order.
2. Stop during the second model call keeps user, tool_call, and tool result; next turn continues.
3. Server SIGKILL at the same point keeps user, tool_call, and tool result after restart; next turn continues.
4. First message of a new chat failing (400) keeps the session (200, not 404), user message, and error event.
5. Timeout during the second model call keeps user, tool_call, tool result, and error event.
6. Halfway-saved turn is never duplicated on stale previous_response_id, resent client_message_id,
   or retry with the same Idempotency-Key.
"""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from urllib.parse import urlsplit

from web_agent_fixture import Fixture
from test_web_default_and_session_agents import launch_unpinned, stop_proc


class ScriptedProvider:
    def __init__(self, handler_fn):
        self._fn = handler_fn
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path == '/v1/models':
                    data = b'{"object":"list","data":[{"id":"tiny","object":"model"}]}'
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_error(404)

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(size))
                res = peer._fn(body, self.path)
                if isinstance(res, tuple) and res[0] == 'err':
                    raw = json.dumps({'error': {'message': res[2]}}).encode()
                    self.send_response(res[1])
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                chunks = []
                if isinstance(res, tuple) and res[0] == 'tool':
                    _, cid, name, args = res
                    chunks.append('data: ' + json.dumps({
                        'id': 'c', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'tiny',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{
                            'index': 0, 'id': cid, 'type': 'function',
                            'function': {'name': name, 'arguments': json.dumps(args)},
                        }]}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': 'c', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'tiny',
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                    }) + '\n\n')
                else:
                    chunks.append('data: ' + json.dumps({
                        'id': 'c', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'tiny',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': res}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': 'c', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'tiny',
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                    }) + '\n\n')
                chunks.append('data: [DONE]\n\n')
                raw = ''.join(chunks).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                    self.wfile.flush()
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.srv.server_address[1]}/v1'

    def __enter__(self):
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_):
        self.srv.shutdown()
        self.srv.server_close()


def write_provider_config(fx, peer):
    cfg_dir = fx.home / '.config' / 'term-llm'
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'config.yaml').write_text(
        'default_provider: ollama\n'
        'providers:\n'
        '  ollama:\n'
        '    type: openai_compatible\n'
        f'    base_url: {peer.url}\n'
        '    model: tiny\n'
        '    api_key: k\n',
        encoding='utf-8',
    )


def req_json(method, url, token, sid='', payload=None, extra_headers=None):
    u = urlsplit(url)
    headers = {'Authorization': f'Bearer {token}'}
    if sid:
        headers['session_id'] = sid
        headers['X-Term-LLM-Session-ID'] = sid
    if extra_headers:
        headers.update(extra_headers)
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=15)
    conn.request(method, u.path + ('?' + u.query if u.query else ''), body, headers)
    resp = conn.getresponse()
    raw = resp.read().decode('utf-8', 'replace')
    conn.close()
    try:
        return resp.status, json.loads(raw)
    except Exception:
        return resp.status, raw


def send_stream(url, sid, token, text, *, prev='', agent='', cid='', idem_key='', out=None):
    u = urlsplit(url)
    cid = cid or f'c-{int(time.time() * 1e6)}'
    payload = {
        'stream': True,
        'client_message_id': cid,
        'input': [{'type': 'message', 'role': 'user', 'content': text, 'client_message_id': cid}],
    }
    if prev:
        payload['previous_response_id'] = prev
    if agent:
        payload['agent'] = agent
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {token}',
        'X-Term-LLM-UI-Version': 'test',
    }
    if sid:
        headers['session_id'] = sid
        headers['X-Term-LLM-Session-ID'] = sid
    if idem_key:
        headers['Idempotency-Key'] = idem_key
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=20)
    conn.request('POST', u.path + '/v1/responses', json.dumps(payload), headers)
    resp = conn.getresponse()
    rsid = resp.headers.get('X-Session-ID', '')
    rrid = resp.headers.get('X-Response-ID', '')
    try:
        raw = resp.read().decode('utf-8', 'replace')
    except Exception:
        raw = ''
    conn.close()
    result = {'status': resp.status, 'sid': rsid, 'rid': rrid, 'raw': raw}
    if out is not None:
        out.update(result)
    return result


def wait_state(url, sid, token, want_active):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        code, st = req_json('GET', f'{url}/v1/sessions/{sid}/state', token, sid)
        if code == 200 and bool(st.get('active_run')) is want_active:
            return st
        time.sleep(0.04)
    raise AssertionError(f'state never reached active_run={want_active}')


def summarize_bodies(doc):
    out = []
    for msg in doc.get('messages') or []:
        parts = []
        for p in msg.get('parts') or []:
            if isinstance(p, dict):
                parts.append((p.get('type'), str(p.get('text') or p.get('tool_name') or p.get('name') or '')[:50]))
        out.append((msg.get('role'), parts))
    return out


def summarize_history(messages):
    out = []
    for m in messages:
        if m.get('role') == 'system':
            continue
        if m.get('tool_calls'):
            out.append((m['role'], 'CALL'))
        else:
            c = m.get('content')
            txt = c if isinstance(c, str) else json.dumps(c)
            out.append((m['role'], txt[:60]))
    return out


def expire_leases(fx):
    db = next(fx.root.rglob('sessions.db'))
    with closing(sqlite3.connect(str(db))) as conn:
        conn.execute("UPDATE serve_response_lifecycle SET lease_expires_at = 1 WHERE state = 'running'")
        conn.commit()


def check_done_stop_kill(binary, mode):
    """Cover done, stop during 2nd model call, and SIGKILL during 2nd model call."""
    gate = threading.Event()
    entered = threading.Event()
    gate2 = threading.Event()
    entered2 = threading.Event()
    seen = []
    step = {'i': 0}
    script = ['R1', 'TOOL', 'DONE' if mode == 'done' else 'NEVER_FINISH', 'R3']

    def handle(body, _path):
        i = step['i']
        step['i'] += 1
        seen.append(body.get('messages') or [])
        if i == 1:
            entered.set()
            gate.wait(15)
        if i == 2 and mode != 'done':
            entered2.set()
            gate2.wait(15)
        r = script[i] if i < len(script) else f'LATE{i}'
        if r == 'TOOL':
            return ('tool', f'c{i}', 'read_file', {'path': str(note)})
        return r

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        note = fx.workspace / 'n.txt'
        note.write_text('NOTE\n', encoding='utf-8')
        write_provider_config(fx, peer)
        flags = ['--default-agent', fx.agent, '--yolo', '--no-projects']
        proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)
        try:
            r1 = send_stream(srv.url, '', fx.token, 'T1', agent=fx.agent, cid='c1')
            assert r1['status'] == 200 and r1['sid'], r1
            sid = r1['sid']
            st1 = wait_state(srv.url, sid, fx.token, False)
            prev1 = st1['lastResponseId']
            assert prev1, st1

            out2 = {}
            t = threading.Thread(
                target=send_stream,
                kwargs=dict(url=srv.url, sid=sid, token=fx.token, text='T2', prev=prev1, cid='c2', idem_key='idem-t2', out=out2),
            )
            t.start()
            assert entered.wait(10), 'T2 round 0 never reached provider'
            st_mid = wait_state(srv.url, sid, fx.token, True)
            rid2 = st_mid['active_response_id']
            gate.set()

            if mode == 'stop':
                assert entered2.wait(10), 'T2 round 1 never reached provider'
                code_c, _ = req_json('POST', f'{srv.url}/v1/responses/{rid2}/cancel', fx.token, sid, payload={})
                assert code_c == 200, code_c
                time.sleep(0.3)
                gate2.set()
            elif mode == 'kill':
                assert entered2.wait(10), 'T2 round 1 never reached provider'
                proc.kill()
                proc.wait()
                time.sleep(0.3)
                gate2.set()

            t.join(15)
            if mode == 'kill':
                # Expire the killed process's lease before restart so follow-up can continue.
                expire_leases(fx)
                proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)

            st2 = wait_state(srv.url, sid, fx.token, False)
            time.sleep(0.15)
            code_m, msgs_doc = req_json('GET', f'{srv.url}/v1/sessions/{sid}/messages', fx.token, sid)
            assert code_m == 200, (code_m, msgs_doc)
            bodies = summarize_bodies(msgs_doc)

            if mode == 'done':
                expected_bodies = [
                    ('user', [('text', 'T1')]),
                    ('assistant', [('text', 'R1')]),
                    ('user', [('text', 'T2')]),
                    ('assistant', [('tool_call', 'read_file')]),
                    ('tool', []),
                    ('assistant', [('text', 'DONE')]),
                ]
            else:
                expected_bodies = [
                    ('user', [('text', 'T1')]),
                    ('assistant', [('text', 'R1')]),
                    ('user', [('text', 'T2')]),
                    ('assistant', [('tool_call', 'read_file')]),
                    ('tool', []),
                ]
            assert bodies == expected_bodies, (mode, bodies, expected_bodies)

            # Halfway-saved turn must never be duplicated on:
            # 1) stale previous_response_id (prev1)
            # 2) resent client_message_id (c2)
            # 3) retry with same Idempotency-Key (idem-t2)
            if mode == 'stop':
                calls_before = len(seen)
                stale = send_stream(srv.url, sid, fx.token, 'STALE', prev=prev1, cid='c-stale')
                assert stale['status'] == 409, stale
                resent = send_stream(srv.url, sid, fx.token, 'T2', prev=st2['lastResponseId'], cid='c2')
                assert resent['status'] == 409, resent
                retry = send_stream(srv.url, sid, fx.token, 'T2', prev=st2['lastResponseId'], cid='c2-retry', idem_key='idem-t2')
                assert retry['status'] in (200, 409), retry
                assert len(seen) == calls_before, 'rejected/replayed retry must not call provider'
                _, after_dup = req_json('GET', f'{srv.url}/v1/sessions/{sid}/messages', fx.token, sid)
                assert summarize_bodies(after_dup) == expected_bodies, summarize_bodies(after_dup)

            # Follow-up T3 continues seamlessly from the persisted transcript.
            seen.clear()
            r3 = send_stream(srv.url, sid, fx.token, 'T3', prev=st2['lastResponseId'], cid='c3')
            assert r3['status'] == 200, r3
            assert len(seen) == 1, len(seen)
            hist = summarize_history(seen[0])
            roles_only = [r for r, _ in hist]
            if mode == 'done':
                assert roles_only == ['user', 'assistant', 'user', 'assistant', 'tool', 'assistant', 'user'], hist
                assert hist[0][1] == 'T1' and hist[1][1] == 'R1' and hist[2][1] == 'T2'
                assert hist[3][1] == 'CALL' and hist[5][1] == 'DONE' and hist[6][1] == 'T3'
            else:
                assert roles_only == ['user', 'assistant', 'user', 'assistant', 'tool', 'user'], hist
                assert hist[0][1] == 'T1' and hist[1][1] == 'R1' and hist[2][1] == 'T2'
                assert hist[3][1] == 'CALL' and hist[5][1] == 'T3'
        finally:
            gate.set()
            gate2.set()
            stop_proc(proc, log)


def check_first_message_failure(binary):
    """First message of a new chat failing (400) keeps the session and user message."""
    seen = []
    calls = {'n': 0}

    def handle(body, _path):
        calls['n'] += 1
        seen.append(body.get('messages') or [])
        if calls['n'] == 1:
            return ('err', 400, 'synthetic upstream 400')
        return 'RECOVERED'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        flags = ['--default-agent', fx.agent, '--yolo', '--no-projects']
        proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)
        try:
            r1 = send_stream(srv.url, '', fx.token, 'FIRST_FAIL', agent=fx.agent, cid='c1')
            assert r1['status'] == 200 and r1['sid'], r1
            assert 'response.failed' in r1['raw'], r1['raw'][:400]
            sid = r1['sid']

            st1 = wait_state(srv.url, sid, fx.token, False)
            assert st1.get('lastResponseId', '').startswith('resp_msg_'), st1

            code_m, msgs = req_json('GET', f'{srv.url}/v1/sessions/{sid}/messages', fx.token, sid)
            assert code_m == 200, (code_m, msgs)
            bodies = summarize_bodies(msgs)
            assert len(bodies) == 2, bodies
            assert bodies[0] == ('user', [('text', 'FIRST_FAIL')]), bodies
            assert bodies[1][0] == 'event' and bodies[1][1][0][0] == 'error', bodies

            # Follow-up with a different client_message_id continues cleanly and includes FIRST_FAIL.
            seen.clear()
            r2 = send_stream(srv.url, sid, fx.token, 'SECOND_OK', prev=st1['lastResponseId'], cid='c2')
            assert r2['status'] == 200 and 'response.completed' in r2['raw'], r2
            assert len(seen) == 1
            hist = summarize_history(seen[0])
            assert hist == [('user', 'FIRST_FAIL'), ('user', 'SECOND_OK')], hist
        finally:
            stop_proc(proc, log)


def check_timeout_preserves_progress(binary):
    """Response timeout during the 2nd model call preserves user + tool call + tool result."""
    gate = threading.Event()
    step = {'i': 0}

    def handle(body, _path):
        i = step['i']
        step['i'] += 1
        if i == 0:
            return ('tool', 'ct1', 'read_file', {'path': str(note)})
        if i == 1:
            gate.wait(10)
            return 'TOO_LATE'
        return 'AFTER_TIMEOUT'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        note = fx.workspace / 'n.txt'
        note.write_text('NOTE\n', encoding='utf-8')
        write_provider_config(fx, peer)
        flags = ['--default-agent', fx.agent, '--yolo', '--no-projects', '--response-timeout', '1s']
        proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)
        try:
            r1 = send_stream(srv.url, '', fx.token, 'TIMED_TURN', agent=fx.agent, cid='ct-1')
            assert r1['status'] == 200 and r1['sid'] and r1['rid'], r1
            sid = r1['sid']
            rid = r1['rid']
            # Wait for the server-side run to finish timing out BEFORE releasing gate!
            st1 = wait_state(srv.url, sid, fx.token, False)
            gate.set()

            code_r, run_doc = req_json('GET', f'{srv.url}/v1/responses/{rid}', fx.token, sid)
            assert code_r == 200 and run_doc.get('status') == 'failed', (code_r, run_doc)

            code_m, msgs = req_json('GET', f'{srv.url}/v1/sessions/{sid}/messages', fx.token, sid)
            assert code_m == 200, (code_m, msgs)
            bodies = summarize_bodies(msgs)
            # First 3 messages must be user, assistant(tool_call), tool (plus timeout error event).
            assert bodies[:3] == [
                ('user', [('text', 'TIMED_TURN')]),
                ('assistant', [('tool_call', 'read_file')]),
                ('tool', []),
            ], bodies
            assert not any(role == 'assistant' and ('text', 'TOO_LATE') in parts for role, parts in bodies), bodies

            r2 = send_stream(srv.url, sid, fx.token, 'CONTINUE_AFTER_TIMEOUT', prev=st1['lastResponseId'], cid='ct-2')
            assert r2['status'] == 200 and 'response.completed' in r2['raw'], r2
        finally:
            gate.set()
            stop_proc(proc, log)


def check_single_row_turn_keeps_tool_steps(binary):
    """Blood once saved a tool turn as one assistant row, with its rounds only in metadata.

    Such a chat must still show its tool steps and send them to the model.
    Go never wrote that layout, so this case runs on Blood only.
    """
    step = {'i': 0}
    seen = []

    def handle(body, _path):
        i = step['i']
        step['i'] += 1
        seen.append(body.get('messages') or [])
        return ('tool', 'c-old', 'read_file', {'path': str(note)}) if i == 0 else 'DONE'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        note = fx.workspace / 'n.txt'
        note.write_text('NOTE\n', encoding='utf-8')
        write_provider_config(fx, peer)
        flags = ['--default-agent', fx.agent, '--yolo', '--no-projects']
        proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)
        try:
            sid = send_stream(srv.url, '', fx.token, 'T1', agent=fx.agent, cid='o1')['sid']
            wait_state(srv.url, sid, fx.token, False)
            stop_proc(proc, log)
            with closing(sqlite3.connect(str(next(fx.root.rglob('sessions.db'))))) as conn:
                gone = conn.execute("DELETE FROM messages WHERE role = 'tool' OR parts LIKE '%tool_call%'").rowcount
                conn.commit()
            assert gone == 2, gone
            proc, log, srv = launch_unpinned(fx, binary, flags, auth=True)
            _, doc = req_json('GET', f'{srv.url}/v1/sessions/{sid}/messages', fx.token, sid)
            assert summarize_bodies(doc) == [
                ('user', [('text', 'T1')]),
                ('assistant', [('tool_activity', 'read_file'), ('text', 'DONE')]),
            ], doc
            state = wait_state(srv.url, sid, fx.token, False)
            seen.clear()
            send_stream(srv.url, sid, fx.token, 'T2', prev=state['lastResponseId'], cid='o2')
            roles = [role for role, _ in summarize_history(seen[0])]
            assert roles == ['user', 'assistant', 'tool', 'assistant', 'user'], seen[0]
        finally:
            stop_proc(proc, log)


def main():
    binary = str(Path(sys.argv[1]).resolve())
    for mode in ('done', 'stop', 'kill'):
        check_done_stop_kill(binary, mode)
    check_first_message_failure(binary)
    check_timeout_preserves_progress(binary)
    if Path(binary).resolve() != Path(os.environ.get('GO_TERM_LLM', '')).resolve():
        check_single_row_turn_keeps_tool_steps(binary)
    print('OK: web turns persist incrementally across done, stop, kill, first-turn failure, timeout, and retries')


if __name__ == '__main__':
    main()
