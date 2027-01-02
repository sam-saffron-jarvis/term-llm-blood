#!/usr/bin/env python3
"""Go cd0a17b94: commit a model switch with the target's first saved answer.

Verifies:
1. During a multi-round tool turn after a model switch, the switch and session
   provider/model are durably committed as soon as the target's first reply/tool
   call is saved (visible mid-turn in /state and sessions.db).
2. A failure or cancellation AFTER that first saved answer ends only the turn;
   the session stays on the target model and subsequent turns continue on it.
3. Normal completion after a mid-turn committed switch finishes with the full
   user -> model_swap event -> assistant transcript.
4. A failure BEFORE the target produces any answer does NOT commit the switch;
   the session remains on the previous model and subsequent turns continue on it.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

from web_agent_fixture import Fixture, tool_call
from test_web_agent_controls import events, finish, json_request, request, start, text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc


class DualPeer:
    """Two OpenAI-compatible routes (/source/v1 and /target/v1) on one local server."""

    def __init__(self, handler_fn):
        self._handler_fn = handler_fn
        self.requests = []
        self._lock = threading.Lock()
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(size))
                side = self.path.strip('/').split('/')[0]
                with peer._lock:
                    idx = sum(1 for s, _ in peer.requests if s == side)
                    peer.requests.append((side, body))
                result = peer._handler_fn(side, body, idx)
                if isinstance(result, tuple) and result[0] == 'error':
                    code, msg = result[1], result[2]
                    raw = json.dumps({'error': {'message': msg}}).encode()
                    self.send_response(code)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                model = body.get('model', 'model')
                chunks = []
                if isinstance(result, tuple) and result[0] == 'tool_and_text':
                    _, lead, call_id, tool_name, tool_args = result
                    args_str = json.dumps(tool_args, separators=(',', ':'))
                    if lead:
                        chunks.append('data: ' + json.dumps({
                            'id': f'{side}-{idx}-t', 'object': 'chat.completion.chunk',
                            'created': 1700000000, 'model': model,
                            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': lead}, 'finish_reason': None}],
                        }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': f'{side}-{idx}-c', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {'tool_calls': [{
                            'index': 0, 'id': call_id, 'type': 'function',
                            'function': {'name': tool_name, 'arguments': args_str},
                        }]}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': f'{side}-{idx}-d', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                    }) + '\n\n')
                else:
                    chunks.append('data: ' + json.dumps({
                        'id': f'{side}-{idx}-a', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': result}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': f'{side}-{idx}-s', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                    }) + '\n\n')
                chunks.append('data: [DONE]\n\n')
                raw = ''.join(chunks).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._thread.join(timeout=3)
        self._server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def configure_dual(fx, peer):
    db_path = fx.root / 'sessions.db'
    fx.config.write_text(f'''\
default_provider: ollama
provider_discovery: config
sessions:
  enabled: true
  path: {db_path}
providers:
  ollama:
    type: openai_compatible
    model: old-model
    base_url: {peer.url}/source/v1
    api_key: fixture-old
  backup:
    type: openai_compatible
    model: new-model
    base_url: {peer.url}/target/v1
    api_key: fixture-new
serve:
  auto_title: false
''', encoding='utf-8')
    return db_path


def send_turn(server, text, *, sid='', agent='', provider='', model='', model_swap=False, token=''):
    import secrets
    cid = 'swap-' + secrets.token_hex(8)
    body = {
        'stream': True,
        'include_server_tools': True,
        'client_message_id': cid,
        'input': [{'type': 'message', 'role': 'user', 'content': text, 'client_message_id': cid}],
    }
    if agent:
        body['agent'] = agent
    if provider:
        body['provider'] = provider
    if model:
        body['model'] = model
    if model_swap:
        body['model_swap'] = {'mode': 'auto', 'fallback': 'none'}
    return request(server, 'POST', '/v1/responses', token=token, sid=sid, payload=body)


def db_session_model(db_path, sid):
    with sqlite3.connect(db_path) as db:
        row = db.execute('SELECT provider_key, model FROM sessions WHERE id = ?', (sid,)).fetchone()
    return row


def db_swap_markers(db_path, sid):
    with sqlite3.connect(db_path) as db:
        rows = db.execute(
            "SELECT text_content FROM messages WHERE session_id = ? AND role = 'event' ORDER BY sequence",
            (sid,),
        ).fetchall()
    out = []
    for (raw,) in rows:
        try:
            parsed = json.loads(raw)
        except Exception:
            continue
        if isinstance(parsed, dict) and parsed.get('type') == 'model_swap':
            out.append(parsed)
    return out


def read_sse_dicts(resp):
    return [ev for ev in events(resp) if isinstance(ev, dict) and 'type' in ev]


def run_midturn_case(binary, outcome):
    """outcome in ('failed', 'cancelled', 'completed')."""
    round2_entered = threading.Event()
    round2_release = threading.Event()

    def handle(side, body, idx):
        if side == 'source':
            return 'Initial reply from old model.'
        # target (backup:new-model)
        if idx == 0:
            return ('tool_and_text', 'looking into it', 'call_r0', 'read_file', {'path': 'note.txt'})
        if idx == 1:
            round2_entered.set()
            round2_release.wait(10)
            if outcome == 'failed':
                return ('error', 500, 'late target failure after first saved answer')
            return 'final answer from target'
        # Turn 3 follow-up on target
        return 'follow-up confirmed on target'

    with DualPeer(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        (fx.workspace / 'note.txt').write_text('hello from note\n', encoding='utf-8')
        db_path = configure_dual(fx, peer)
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            # Turn 1: initial turn on ollama:old-model
            with send_turn(server, 'Start on old model', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                done1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in done1), done1
            assert text_of(done1) == 'Initial reply from old model.', done1
            assert db_session_model(db_path, sid) == ('ollama', 'old-model')

            # Turn 2: switch to backup:new-model; target calls read_file in round 0,
            # then pauses at round 1 so we can inspect mid-turn persistence!
            evs2 = []

            def consume_turn2(holder):
                with send_turn(
                    server, 'Switch and read note.txt', sid=sid,
                    provider='backup', model='new-model', model_swap=True, token=fx.token,
                ) as (_, resp):
                    holder['rid'] = resp.headers['X-Response-ID']
                    for ev in events(resp):
                        if isinstance(ev, dict) and 'type' in ev:
                            evs2.append(ev)

            holder = {}
            t = threading.Thread(target=consume_turn2, args=(holder,), daemon=True)
            t.start()

            assert round2_entered.wait(8), (outcome, 'target never reached round 2', peer.requests, evs2)

            # MID-TURN CHECK (while round 1 is still paused on the target!):
            # Switch MUST already be committed in /state AND in sessions.db!
            state_mid = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
            assert (state_mid.get('provider'), state_mid.get('model')) == ('backup', 'new-model'), (
                outcome, 'mid-turn state did not reflect committed switch', state_mid,
            )
            assert db_session_model(db_path, sid) == ('backup', 'new-model'), (
                outcome, 'mid-turn DB did not commit switch with first saved answer', db_session_model(db_path, sid),
            )
            markers_mid = db_swap_markers(db_path, sid)
            assert len(markers_mid) == 1 and markers_mid[0].get('status') == 'succeeded' and markers_mid[0].get('strategy') == 'naive', (
                outcome, 'mid-turn marker missing or not succeeded', markers_mid,
            )

            if outcome == 'cancelled':
                rid = holder.get('rid') or state_mid['active_response_id']
                json_request(server, 'POST', f'/v1/responses/{rid}/cancel', payload={}, sid=sid, token=fx.token)
            round2_release.set()
            t.join(timeout=8)
            assert not t.is_alive(), (outcome, 'turn 2 stream did not finish')

            expected_terminal = {
                'failed': 'response.failed',
                'cancelled': 'response.cancelled',
                'completed': 'response.completed',
            }[outcome]
            assert any(e['type'] == expected_terminal for e in evs2), (outcome, evs2)

            # Switch MUST still be committed after turn ends (even on late failure/cancel)!
            assert db_session_model(db_path, sid) == ('backup', 'new-model'), (outcome, db_session_model(db_path, sid))
            markers_after = db_swap_markers(db_path, sid)
            assert len(markers_after) == 1 and markers_after[0].get('status') == 'succeeded', (outcome, markers_after)

            # Verify persisted transcript contains the model_swap event and Round 0's tool activity.
            boot = json_request(
                server, 'GET',
                f'/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}',
                sid=sid, token=fx.token,
            )
            msgs = boot['selected_transcript']['bodies']['messages']
            event_msgs = [
                m for m in msgs
                if m.get('role') == 'event' and any(p.get('type') == 'model_swap' for p in m.get('parts', []))
            ]
            assert len(event_msgs) == 1, (outcome, msgs)
            assert event_msgs[0]['parts'][0]['model_swap']['status'] == 'succeeded', (outcome, event_msgs)
            asst_parts = [p for m in msgs if m.get('role') == 'assistant' for p in m.get('parts', [])]
            assert any(p.get('type') in ('tool_activity', 'tool_call') and p.get('tool_name') == 'read_file' for p in asst_parts), (
                outcome, msgs,
            )

            # Turn 3: follow-up turn MUST continue on backup:new-model without calling source!
            source_before = sum(1 for s, _ in peer.requests if s == 'source')
            with send_turn(server, 'Follow up after switch', sid=sid, token=fx.token) as (_, resp):
                done3 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in done3), done3
            assert text_of(done3) == 'follow-up confirmed on target', done3
            source_after = sum(1 for s, _ in peer.requests if s == 'source')
            assert source_after == source_before, (outcome, 'follow-up wrongly returned to source', peer.requests)
        finally:
            round2_release.set()
            stop_proc(proc, log_file)


def run_early_failure_rollback(binary):
    """A target failure BEFORE the first saved answer must NOT commit the switch."""
    def handle(side, body, idx):
        if side == 'source':
            return 'Initial reply.' if idx == 0 else 'Continued on old model.'
        return ('error', 500, 'target failed before producing any answer')

    with DualPeer(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        db_path = configure_dual(fx, peer)
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'First turn', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                assert any(e['type'] == 'response.completed' for e in read_sse_dicts(resp))
            assert db_session_model(db_path, sid) == ('ollama', 'old-model')

            # Attempt switch to backup:new-model; target fails on Round 0 before answering.
            with send_turn(
                server, 'Switch to failing target', sid=sid,
                provider='backup', model='new-model', model_swap=True, token=fx.token,
            ) as (_, resp):
                evs = read_sse_dicts(resp)
            assert any(e['type'] == 'response.failed' for e in evs), evs
            switches = [e for e in evs if e.get('type') == 'response.model_switch']
            assert [s.get('swap_status') for s in switches] == ['started', 'failed'], switches

            # Session MUST still be on ollama:old-model in DB and /state!
            assert db_session_model(db_path, sid) == ('ollama', 'old-model'), db_session_model(db_path, sid)
            assert all(m.get('status') != 'succeeded' for m in db_swap_markers(db_path, sid)), db_swap_markers(db_path, sid)
            state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
            assert (state.get('provider'), state.get('model')) == ('ollama', 'old-model'), state

            # Follow-up continues seamlessly on ollama:old-model.
            with send_turn(server, 'Stay on old model', sid=sid, token=fx.token) as (_, resp):
                done = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in done), done
            assert text_of(done) == 'Continued on old model.', done
        finally:
            stop_proc(proc, log_file)


def main():
    binary = Path(sys.argv[1]).resolve()
    for outcome in ('failed', 'cancelled', 'completed'):
        run_midturn_case(binary, outcome)
    run_early_failure_rollback(binary)
    print('model switch commits with first saved answer ok')


if __name__ == '__main__':
    main()
