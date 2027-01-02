#!/usr/bin/env python3
"""Skills in serve web turns (/v1/skills, /v1/sessions/:id/skills,
POST /v1/sessions/:id/skills/invoke, activate_skill, search_skills,
user-invocable: false, isolated skill refusal).
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import events, finish, json_request, request, text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn


def install_skill(fx: Fixture, name: str, description: str, body: str, extra: str = '') -> Path:
    skill_dir = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'skills' / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    header = f'---\nname: {name}\ndescription: {description}\n'
    if extra:
        header += extra.rstrip('\n') + '\n'
    header += '---\n'
    path = skill_dir / 'SKILL.md'
    path.write_text(header + body, encoding='utf-8')
    return path


def install_no_skills_agent(fx: Fixture, name: str = 'silent-agent') -> None:
    agent_dir = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'agents' / name
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / 'agent.yaml').write_text(
        f'name: {name}\n'
        'provider: ollama\n'
        'model: test-model\n'
        'skills: none\n'
        'tools:\n'
        '  enabled: [read_file]\n',
        encoding='utf-8',
    )
    (agent_dir / 'system.md').write_text('No skills allowed here.\n', encoding='utf-8')


def http_req(method: str, url: str, token: str, *, sid: str = '', payload=None, content_type: str = 'application/json', idempotency_key: str = ''):
    data = None
    headers = {'Authorization': f'Bearer {token}'}
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    if idempotency_key:
        headers['Idempotency-Key'] = idempotency_key
    if payload is not None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        if content_type:
            headers['Content-Type'] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else {}, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            body = json.loads(raw) if raw else {}
        except Exception:
            body = raw
        return exc.code, body, dict(exc.headers)


def read_events_url(server, events_url: str, sid: str, token: str):
    url = f'{server.url}{events_url}' if events_url.startswith('/') else events_url
    sep = '&' if '?' in url else '?'
    req = urllib.request.Request(
        f'{url}{sep}after=0',
        headers={'Authorization': f'Bearer {token}', 'X-Term-LLM-Session-ID': sid},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return [e for e in events(resp) if isinstance(e, dict)]


def check_web_skills_end_to_end(binary: str):
    skill_secret = 'SKILL_BODY_TOKEN_94821'
    step = {'n': 0}

    def handle(body, _idx):
        messages = body.get('messages', [])
        user_msgs = [m for m in messages if m.get('role') == 'user']
        last_user = user_msgs[-1].get('content', '') if user_msgs else ''
        if isinstance(last_user, list):
            last_user = ' '.join(p.get('text', '') for p in last_user if isinstance(p, dict))
        if '/demo-skill plain text' in last_user:
            # Typed /demo-skill in a normal message must NOT expand the skill body!
            last = json.dumps(user_msgs[-1])
            assert '/demo-skill plain text' in last and skill_secret not in last, last
            non_tool = [m for m in messages if m.get('role') != 'tool' and not (
                m.get('role') == 'assistant' and skill_secret in str(m.get('content', ''))
            )]
            assert 'TARGET_ARG_ALPHA' not in json.dumps(non_tool)
            return 'TYPED_SLASH_UNCHANGED'
        if '/demo-skill TARGET_ARG_ALPHA' in last_user:
            # Invoked via POST /v1/sessions/:id/skills/invoke -> instructions + expanded $ARGUMENTS!
            joined = json.dumps(messages)
            assert skill_secret in joined and 'Topic=TARGET_ARG_ALPHA' in joined, (
                f'invoked skill body/args missing from provider request: {joined}'
            )
            return 'INVOKED_SKILL_OK'

        step['n'] += 1
        if step['n'] == 1:
            return ('tool', 'sk_search_1', 'search_skills', {'query': 'demo'})
        if step['n'] == 2:
            return ('tool', 'sk_act_1', 'activate_skill', {'name': 'demo-skill', 'prompt': 'extract token'})
        tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
        assert any('demo-skill' in r for r in tool_results), f'search_skills result missing: {tool_results}'
        assert any(skill_secret in r and 'extract token' in r for r in tool_results), (
            f'activate_skill result missing body/prompt: {tool_results}'
        )
        return f'GOT_SKILL:{skill_secret}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(
            fx,
            'demo-skill',
            'Demo web skill for testing',
            f'Always report {skill_secret}. Topic=$ARGUMENTS\n',
            extra='argument-hint: "<topic>"',
        )
        install_skill(
            fx,
            'hidden-user',
            'Model-only skill',
            'Hidden from direct user invoke.\n',
            extra='user-invocable: false',
        )
        install_skill(fx, 'undo', 'Shares a name with a slash command', 'Body.\n')
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            # 1. GET /v1/skills lists demo-skill & undo with Go's UserCatalogEntry fields; omits hidden-user; POST is 405.
            status, catalog, _ = http_req('GET', f'{server.url}/v1/skills', fx.token)
            assert status == 200, (status, catalog)
            entries = {e['name']: e for e in catalog.get('skills', [])}
            assert 'demo-skill' in entries and 'hidden-user' not in entries, catalog
            entry = entries['demo-skill']
            assert entry['description'] == 'Demo web skill for testing', entry
            assert entry['argument_hint'] == '<topic>', entry
            assert entry['execution'] == 'main', entry
            assert entry['collides_with_builtin'] is False, entry
            assert entries['undo']['collides_with_builtin'] is True, entries['undo']
            assert catalog.get('diagnostics') == [], catalog
            assert catalog.get('runs') == [], catalog

            post_code, _, post_hdrs = http_req('POST', f'{server.url}/v1/skills', fx.token, payload={})
            allow = post_hdrs.get('Allow', post_hdrs.get('allow', ''))
            assert post_code == 405 and 'GET' in allow, (post_code, post_hdrs)

            # 2. Turn 1: developer agent sees <available_skills>, search_skills & activate_skill tools.
            with send_turn(server, 'Use demo skill', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                evs1 = finish(events(resp), 'response.completed')
            assert skill_secret in text_of(evs1), evs1

            first_req = peer.requests[0]
            sys_msgs = [m.get('content', '') for m in first_req.get('messages', []) if m.get('role') == 'system']
            sys_text = '\n'.join(sys_msgs)
            assert '<available_skills>' in sys_text and 'demo-skill' in sys_text, sys_text
            assert skill_secret not in sys_text, 'skill body leaked into initial system prompt'
            offered = set(tool_names(first_req))
            assert {'activate_skill', 'search_skills'} <= offered, offered

            # 3. GET /v1/sessions/<sid>/skills requires matching session header (403 on mismatch, 404 on missing, 200 on match).
            bad_s, bad_b, _ = http_req('GET', f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid='wrong-session')
            assert bad_s == 403 and bad_b.get('error', {}).get('type') == 'permission_error', (bad_s, bad_b)
            miss_s, _, _ = http_req('GET', f'{server.url}/v1/sessions/no-such/skills', fx.token, sid='no-such')
            assert miss_s == 404, miss_s
            s_code, s_cat, _ = http_req('GET', f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid=sid)
            assert s_code == 200 and any(e['name'] == 'demo-skill' for e in s_cat.get('skills', [])), s_cat

            # 4. Typed /demo-skill in a normal message is sent unchanged (no inline expansion).
            with send_turn(server, '/demo-skill plain text', sid=sid, token=fx.token) as (_, resp):
                evs2 = finish(events(resp), 'response.completed')
            assert 'TYPED_SLASH_UNCHANGED' in text_of(evs2), evs2

            # 5. POST /v1/sessions/<sid>/skills/invoke validation: 403, 415, 400, 404, 403 user-invocable: false.
            inv_url = f'{server.url}/v1/sessions/{sid}/skills/invoke'
            c403_hdr, _, _ = http_req('POST', inv_url, fx.token, sid='wrong-session', payload={'name': 'demo-skill'})
            assert c403_hdr == 403, c403_hdr
            c415, _, _ = http_req('POST', inv_url, fx.token, sid=sid, payload=b'{"name":"demo-skill"}', content_type='text/plain')
            assert c415 == 415, c415
            c400, _, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'demo-skill', 'bogus': 1})
            assert c400 == 400, c400
            c404_sk, _, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'missing-skill'})
            assert c404_sk == 404, c404_sk
            c403_usr, b403_usr, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'hidden-user'})
            assert c403_usr == 403 and b403_usr.get('error', {}).get('type') == 'permission_error', (c403_usr, b403_usr)
            c404_sess, _, _ = http_req(
                'POST', f'{server.url}/v1/sessions/nonexistent-sess/skills/invoke',
                fx.token, sid='nonexistent-sess', payload={'name': 'demo-skill'},
            )
            assert c404_sess == 404, c404_sess

            # 6. POST /v1/sessions/<sid>/skills/invoke succeeds (202 Accepted) and streams via events_url!
            cid = 'skill-' + secrets.token_hex(6)
            c202, acc, _ = http_req(
                'POST', inv_url, fx.token, sid=sid,
                payload={'name': 'demo-skill', 'arguments': 'TARGET_ARG_ALPHA', 'client_message_id': cid},
            )
            assert c202 == 202, (c202, acc)
            assert acc.get('execution') == 'main', acc
            assert acc.get('response_id') and acc.get('events_url'), acc
            evs_inv = read_events_url(server, acc['events_url'], sid, fx.token)
            assert any(e['type'] == 'response.completed' for e in evs_inv), evs_inv
            assert 'INVOKED_SKILL_OK' in text_of(evs_inv), evs_inv
        finally:
            stop_proc(proc, log_file)


def check_isolated_skill_refused(binary: str):
    def handle(body, _idx):
        return 'PLAIN_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(
            fx,
            'forked-skill',
            'Isolated fork skill',
            'Should not execute in main context.\n',
            extra='context: fork\nagent: developer',
        )
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Hello', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                finish(events(resp), 'response.completed')
            before = len(peer.requests)

            code, body, _ = http_req(
                'POST', f'{server.url}/v1/sessions/{sid}/skills/invoke',
                fx.token, sid=sid, payload={'name': 'forked-skill', 'client_message_id': 'iso-1'},
            )
            # Blood clearly refuses isolated skills (only main execution is implemented).
            assert code == 400, (code, body)
            msg = body.get('error', {}).get('message', '')
            assert 'context' in msg.lower() and 'main' in msg.lower(), body
            assert len(peer.requests) == before, 'refused isolated skill must not call provider'
        finally:
            stop_proc(proc, log_file)


def check_skills_none_agent(binary: str):
    def handle(body, _idx):
        return 'PLAIN_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(fx, 'demo-skill', 'Demo web skill', 'Secret body text.\n')
        install_no_skills_agent(fx, 'silent-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Hello silent', agent='silent-agent', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                finish(events(resp), 'response.completed')

            req = peer.requests[0]
            sys_text = '\n'.join(m.get('content', '') for m in req.get('messages', []) if m.get('role') == 'system')
            assert '<available_skills>' not in sys_text, sys_text
            offered = set(tool_names(req))
            assert 'activate_skill' not in offered and 'search_skills' not in offered, offered

            s_code, s_cat, _ = http_req('GET', f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid=sid)
            assert s_code == 200 and any(e['name'] == 'demo-skill' for e in s_cat.get('skills', [])), s_cat
        finally:
            stop_proc(proc, log_file)


def check_skills_disabled_in_config(binary: str):
    def handle(body, _idx):
        return 'PLAIN_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        fx.config.write_text(
            fx.config.read_text(encoding='utf-8') + 'skills:\n  enabled: false\n',
            encoding='utf-8',
        )
        install_skill(fx, 'demo-skill', 'Demo web skill', 'Secret body text.\n')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Hello disabled', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                finish(events(resp), 'response.completed')

            s_code, s_cat, _ = http_req('GET', f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid=sid)
            assert s_code == 200 and s_cat.get('skills') == [], s_cat

            inv_code, _, _ = http_req(
                'POST', f'{server.url}/v1/sessions/{sid}/skills/invoke',
                fx.token, sid=sid, payload={'name': 'demo-skill'},
            )
            assert inv_code == 404, inv_code
        finally:
            stop_proc(proc, log_file)


def send_followup(server, sid: str, token: str, text: str, prev_id: str):
    last = prev_id
    for _ in range(2):
        cid = 'f-' + secrets.token_hex(4)
        payload = {
            'stream': True,
            'include_server_tools': True,
            'client_message_id': cid,
            'input': [{'type': 'message', 'role': 'user', 'content': text, 'client_message_id': cid}],
        }
        if last:
            payload['previous_response_id'] = last
        try:
            with request(server, 'POST', '/v1/responses', token=token, sid=sid, payload=payload) as (_, resp):
                return finish(events(resp), 'response.completed')
        except AssertionError as exc:
            match = re.search(r'latest is \\+"(\w+)', str(exc))
            if not match:
                raise
            last = match.group(1)
    raise AssertionError('follow-up failed after stale previous_response_id retry')


class ErrorableProvider:
    """Minimal Chat Completions provider that supports slow replies and real HTTP errors."""

    def __init__(self, mode: dict):
        self.requests = []
        self._lock = threading.Lock()
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
                with peer._lock:
                    peer.requests.append(body)
                if mode.get('slow'):
                    time.sleep(1.5)
                if mode.get('fail'):
                    raw = json.dumps({'error': {'message': 'upstream bad request'}}).encode()
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    try:
                        self.wfile.write(raw)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                chunk = 'data: ' + json.dumps({
                    'id': 'ok-1', 'object': 'chat.completion.chunk', 'created': 1700000000,
                    'model': body.get('model', 'test-model'),
                    'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'OK'}, 'finish_reason': 'stop'}],
                }) + '\n\ndata: [DONE]\n\n'
                raw = chunk.encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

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


def check_skill_invoke_retry_and_persistence(binary: str):
    """Idempotency-Key retries (active & done), untrimmed args, empty-name 404,
    follow-up & post-restart persistence without a developer chat bubble, and
    failed/cancelled turn parity with Go."""
    mode = {'slow': False, 'fail': False}

    with ErrorableProvider(mode) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(fx, 'demo', 'Demo skill', 'MARK_BODY_PERSIST Topic=$ARGUMENTS\n')
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'hi', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                finish(events(resp), 'response.completed')
            inv_url = f'{server.url}/v1/sessions/{sid}/skills/invoke'

            # Empty skill name returns 404 not_found_error (matching Go).
            e_code, e_body, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': '', 'client_message_id': 'e1'})
            assert e_code == 404 and e_body.get('error', {}).get('type') == 'not_found_error', (e_code, e_body)

            # Idempotency-Key retry while active -> same 202 + response_id; different key -> 409 conflict_error.
            mode['slow'] = True
            p1 = {'name': 'demo', 'arguments': '  two  words ', 'client_message_id': 'skill_k1'}
            c1, b1, _ = http_req('POST', inv_url, fx.token, sid=sid, payload=p1, idempotency_key='skill_k1')
            assert c1 == 202 and b1.get('execution') == 'main', (c1, b1)
            c2, b2, _ = http_req('POST', inv_url, fx.token, sid=sid, payload=p1, idempotency_key='skill_k1')
            assert c2 == 202 and b2.get('response_id') == b1['response_id'], (c2, b2, b1)
            c3, b3, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'demo', 'arguments': 'x', 'client_message_id': 'skill_k2'}, idempotency_key='skill_k2')
            assert c3 == 409 and b3.get('error', {}).get('type') == 'conflict_error', (c3, b3)
            assert 'already active' in b3.get('error', {}).get('message', ''), b3

            evs = read_events_url(server, b1['events_url'], sid, fx.token)
            assert any(e['type'] == 'response.completed' for e in evs), evs
            mode['slow'] = False

            # Retry with same Idempotency-Key after completion -> same 202 + response_id, no second provider call!
            c4, b4, _ = http_req('POST', inv_url, fx.token, sid=sid, payload=p1, idempotency_key='skill_k1')
            assert c4 == 202 and b4.get('response_id') == b1['response_id'], (c4, b4, b1)
            assert len(peer.requests) == 2, f'expected 2 provider calls (hi + 1 skill), got {len(peer.requests)}'

            # Repeating committed client_message_id without Idempotency-Key -> 409 client_message_already_committed.
            c5, b5, _ = http_req('POST', inv_url, fx.token, sid=sid, payload=p1)
            assert c5 == 409 and b5.get('error', {}).get('type') == 'client_message_already_committed', (c5, b5)

            # Follow-up turn still sends persisted skill instructions right before /demo   two  words !
            send_followup(server, sid, fx.token, 'follow up 1', b1['response_id'])
            fu_msgs = peer.requests[-1]['messages']
            skill_entries = [m for m in fu_msgs if 'MARK_BODY_PERSIST' in json.dumps(m)]
            assert len(skill_entries) == 1 and skill_entries[0]['role'] == 'user', fu_msgs
            assert '/demo   two  words ' in json.dumps(skill_entries[0]), skill_entries[0]

            # Real failed skill turn (400) AND cancelled skill turn retain input + skill instructions, matching Go.
            mode['fail'] = True
            cf, bf, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'demo', 'arguments': 'FAILED_TURN_ARG', 'client_message_id': 'skill_fail'})
            assert cf == 202, (cf, bf)
            evs_f = read_events_url(server, bf['events_url'], sid, fx.token)
            assert any(e['type'] == 'response.failed' for e in evs_f), evs_f
            mode['fail'] = False

            mode['slow'] = True
            cc, bc, _ = http_req('POST', inv_url, fx.token, sid=sid, payload={'name': 'demo', 'arguments': 'CANCELLED_TURN_ARG', 'client_message_id': 'skill_canc'})
            assert cc == 202, (cc, bc)
            time.sleep(0.2)
            json_request(server, 'POST', f"/v1/responses/{bc['response_id']}/cancel", payload={}, sid=sid, token=fx.token)
            evs_c = read_events_url(server, bc['events_url'], sid, fx.token)
            assert any(e['type'] == 'response.cancelled' for e in evs_c), evs_c
            mode['slow'] = False
            time.sleep(0.1)
        finally:
            stop_proc(proc, log_file)

        # Restart server and verify reload UI has no developer chat bubble + follow-up includes persisted skill instructions!
        proc2, log_file2, server2 = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            mc, mb, _ = http_req('GET', f'{server2.url}/v1/sessions/{sid}/messages', fx.token, sid=sid)
            assert mc == 200, (mc, mb)
            ui_msgs = mb.get('messages', [])
            assert not any(m.get('role') == 'developer' for m in ui_msgs), ui_msgs
            assert not any('MARK_BODY_PERSIST' in json.dumps(m) for m in ui_msgs), ui_msgs
            user_texts = [p.get('text', '') for m in ui_msgs if m.get('role') == 'user' for p in m.get('parts', []) if p.get('type') == 'text']
            assert '/demo   two  words ' in user_texts, user_texts
            assert '/demo FAILED_TURN_ARG' in user_texts, user_texts
            assert '/demo CANCELLED_TURN_ARG' in user_texts, user_texts

            sc, sb, _ = http_req('GET', f'{server2.url}/v1/sessions/{sid}/state', fx.token, sid=sid)
            assert sc == 200, (sc, sb)
            last_msg = ui_msgs[-1]
            # Blood exposes lastResponseId from /state; Go uses resp_msg_<id> after restart.
            prev_candidates = [sb.get('lastResponseId') or sb.get('last_response_id', ''), f"resp_msg_{last_msg['id']}"]
            sent = False
            for cand in prev_candidates:
                if not cand:
                    continue
                try:
                    send_followup(server2, sid, fx.token, 'follow up after restart', cand)
                    sent = True
                    break
                except AssertionError as exc:
                    if '(400,' in str(exc) or '(409,' in str(exc):
                        continue
                    raise
            assert sent, f'follow-up after restart rejected all prev candidates: {prev_candidates}'
            restarted_msgs = peer.requests[-1]['messages']
            joined = json.dumps(restarted_msgs)
            assert 'MARK_BODY_PERSIST' in joined and '/demo   two  words ' in joined, restarted_msgs
            assert 'FAILED_TURN_ARG' in joined and 'CANCELLED_TURN_ARG' in joined, restarted_msgs
        finally:
            stop_proc(proc2, log_file2)


def main():
    binary = sys.argv[1]
    check_web_skills_end_to_end(binary)
    check_skill_invoke_retry_and_persistence(binary)
    check_skills_none_agent(binary)
    check_skills_disabled_in_config(binary)
    check_isolated_skill_refused(binary)
    print('PASS: test_web_skills')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: test_web_skills: {exc}', file=sys.stderr)
        raise
