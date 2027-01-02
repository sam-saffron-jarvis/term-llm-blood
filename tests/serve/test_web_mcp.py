#!/usr/bin/env python3
"""Task 8c: MCP servers in serve web agent turns (agent.yaml mcp:, /v1/sessions/:id/mcp,
non-blocking slow calls + Stop cancel, policy enforcement 403 + cleanPersistedMCPSelection,
and restart persistence). Runs identically against both Blood and Go binaries."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import events, json_request, text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn


def sse_dicts(resp):
    return [ev for ev in events(resp) if isinstance(ev, dict)]


class FakeMcpHttpServer:
    """Minimal loopback Streamable HTTP MCP server with optional slow-call / slow-init hooks."""

    def __init__(self, *, init_delay=0.0, call_delay=0.0):
        self.calls = []
        self.init_delay = init_delay
        self.call_delay = call_delay
        self.call_entered = threading.Event()
        self.call_release = threading.Event()
        self.init_entered = threading.Event()
        self.init_release = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def _send_json(self, code, payload):
                raw = json.dumps(payload).encode()
                try:
                    self.send_response(code)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                msg = json.loads(self.rfile.read(size))
                method = msg.get('method', '')
                req_id = msg.get('id')
                if method == 'initialize':
                    if owner.init_delay > 0:
                        owner.init_entered.set()
                        owner.init_release.wait(owner.init_delay)
                    self._send_json(200, {
                        'jsonrpc': '2.0',
                        'id': req_id,
                        'result': {
                            'protocolVersion': '2025-03-26',
                            'capabilities': {'tools': {}},
                            'serverInfo': {'name': 'greeter', 'version': '1.0'},
                        },
                    })
                elif method == 'notifications/initialized':
                    try:
                        self.send_response(202)
                        self.send_header('Content-Length', '0')
                        self.end_headers()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif method == 'tools/list':
                    self._send_json(200, {
                        'jsonrpc': '2.0',
                        'id': req_id,
                        'result': {
                            'tools': [{
                                'name': 'greet',
                                'description': 'Greet someone by name',
                                'inputSchema': {
                                    'type': 'object',
                                    'properties': {'name': {'type': 'string'}},
                                    'required': ['name'],
                                },
                            }],
                        },
                    })
                elif method == 'tools/call':
                    params = msg.get('params', {})
                    tool_name = params.get('name', '')
                    args = params.get('arguments', {})
                    owner.calls.append((tool_name, args))
                    if owner.call_delay > 0:
                        owner.call_entered.set()
                        owner.call_release.wait(owner.call_delay)
                    who = args.get('name', 'world')
                    self._send_json(200, {
                        'jsonrpc': '2.0',
                        'id': req_id,
                        'result': {
                            'content': [{'type': 'text', 'text': f'hi {who} from mcp'}],
                            'isError': False,
                        },
                    })
                else:
                    self._send_json(200, {
                        'jsonrpc': '2.0',
                        'id': req_id,
                        'error': {'code': -32601, 'message': f'unknown method {method}'},
                    })

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_port}/mcp'
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True)
        self._thread.start()

    def close(self):
        self.call_release.set()
        self.init_release.set()
        self._server.shutdown()
        self._thread.join(timeout=3)
        self._server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def write_mcp_json(fx: Fixture, servers: dict) -> Path:
    path = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'mcp.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'servers': servers}), encoding='utf-8')
    return path


def install_mcp_agent(fx: Fixture, name: str = 'mcp-agent') -> None:
    agent_dir = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'agents' / name
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / 'agent.yaml').write_text(
        f'name: {name}\n'
        'provider: ollama\n'
        'model: test-model\n'
        'mcp:\n'
        '  - name: greeter\n'
        'tools:\n'
        '  enabled: [read_file]\n',
        encoding='utf-8',
    )
    (agent_dir / 'system.md').write_text('Use the greeter MCP server.\n', encoding='utf-8')


def http_json(method: str, url: str, token: str, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {'Authorization': f'Bearer {token}'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def check_agent_session_and_restart_persistence(binary: str):
    """Agent default mcp:, draft selection, disabling, AND persistence across server restart."""
    step = {'n': 0}

    def handle(body, _idx):
        messages = body.get('messages', [])
        offered = set(tool_names(body))
        step['n'] += 1
        if step['n'] == 1:
            assert 'greeter__greet' in offered, f'greeter__greet missing from tools: {offered}'
            return ('tool', 'mcp_call_1', 'greeter__greet', {'name': 'Sam'})
        if step['n'] == 2:
            tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
            assert any('hi Sam from mcp' in r for r in tool_results), tool_results
            return 'MCP_GREET_OK'
        if step['n'] == 3:
            assert 'greeter__greet' in offered, f'draft-enabled greeter__greet missing: {offered}'
            return ('tool', 'mcp_call_2', 'greeter__greet', {'name': 'Draft'})
        if step['n'] == 4:
            tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
            assert any('hi Draft from mcp' in r for r in tool_results), tool_results
            return 'DRAFT_MCP_OK'
        if step['n'] == 5:
            # Turn 2 after server restart on sid2 (with greeter persisted!)
            assert 'greeter__greet' in offered, f'restarted greeter__greet missing: {offered}'
            return ('tool', 'mcp_call_3', 'greeter__greet', {'name': 'AfterRestart'})
        if step['n'] == 6:
            tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
            assert any('hi AfterRestart from mcp' in r for r in tool_results), tool_results
            return 'RESTART_MCP_OK'
        # Turn 3 after disabling greeter via PATCH /v1/sessions/<sid2>/mcp
        assert 'greeter__greet' not in offered, f'disabled greeter__greet still offered: {offered}'
        return 'DISABLED_MCP_OK'

    with FakeMcpHttpServer() as mcp_srv, ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': mcp_srv.url}})
        install_mcp_agent(fx, 'mcp-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--approval', 'prompt', '--no-projects'], auth=True,
        )
        try:
            # 1. Agent with `mcp: [{name: greeter}]` starts greeter and executes greeter__greet.
            with send_turn(server, 'Greet Sam', agent='mcp-agent', token=fx.token) as (_, resp):
                sid1 = resp.headers['X-Session-ID']
                evs1 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs1), evs1
            assert 'MCP_GREET_OK' in text_of(evs1), evs1
            assert mcp_srv.calls == [('greet', {'name': 'Sam'})], mcp_srv.calls

            code, state = http_json('GET', f'{server.url}/v1/sessions/{sid1}/mcp', fx.token)
            assert code == 200 and state.get('enabled') == ['greeter'], (code, state)

            # 2. Draft MCP selection: unknown server returns 400; valid server promotes onto new session.
            bad_code, bad_body = http_json('PATCH', f'{server.url}/v1/sessions/draft_abc/mcp', fx.token, {'enabled': ['nope']})
            assert bad_code == 400 and 'not configured' in json.dumps(bad_body), (bad_code, bad_body)

            ok_code, ok_body = http_json('PATCH', f'{server.url}/v1/sessions/draft_abc/mcp', fx.token, {'enabled': ['greeter']})
            assert ok_code == 200 and ok_body.get('enabled') == ['greeter'], (ok_code, ok_body)

            cid = 'draft-' + secrets.token_hex(6)
            req_body = json.dumps({
                'stream': True,
                'include_server_tools': True,
                'agent': 'developer',
                'client_message_id': cid,
                'input': [{'type': 'message', 'role': 'user', 'content': 'Greet Draft', 'client_message_id': cid}],
            }).encode()
            req = urllib.request.Request(
                f'{server.url}/v1/responses',
                data=req_body,
                method='POST',
                headers={
                    'Authorization': f'Bearer {fx.token}',
                    'Content-Type': 'application/json',
                    'X-Term-LLM-UI-Version': '1',
                    'X-Term-LLM-Draft-ID': 'draft_abc',
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sid2 = resp.headers['X-Session-ID']
                evs2 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs2), evs2
            assert 'DRAFT_MCP_OK' in text_of(evs2), evs2
        finally:
            stop_proc(proc, log_file)

        # 3. Restart server with the SAME sessions.db: sid2 MUST retain `greeter`!
        proc2, log_file2, server2 = launch_unpinned(
            fx, binary, ['--approval', 'prompt', '--no-projects'], auth=True,
        )
        try:
            code_r, state_r = http_json('GET', f'{server2.url}/v1/sessions/{sid2}/mcp', fx.token)
            assert code_r == 200 and state_r.get('enabled') == ['greeter'], (code_r, state_r)

            with send_turn(server2, 'Greet after restart', sid=sid2, token=fx.token) as (_, resp):
                evs_r = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs_r), evs_r
            assert 'RESTART_MCP_OK' in text_of(evs_r), evs_r
            assert ('greet', {'name': 'AfterRestart'}) in mcp_srv.calls, mcp_srv.calls

            # Disable greeter via PATCH and verify Turn 3 does NOT offer greeter__greet.
            dis_code, dis_body = http_json('PATCH', f'{server2.url}/v1/sessions/{sid2}/mcp', fx.token, {'enabled': []})
            assert dis_code == 200 and dis_body.get('enabled') == [], (dis_code, dis_body)

            with send_turn(server2, 'Now without MCP', sid=sid2, token=fx.token) as (_, resp):
                evs3 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs3), evs3
            assert 'DISABLED_MCP_OK' in text_of(evs3), evs3
        finally:
            stop_proc(proc2, log_file2)


def check_slow_mcp_nonblocking_and_cancellable(binary: str):
    """Point 1: a slow MCP call must NOT freeze GET /v1/sessions, and Stop must cancel it."""
    def handle(body, _idx):
        return ('tool', 'mcp_slow_1', 'greeter__greet', {'name': 'Slow'})

    with FakeMcpHttpServer(call_delay=6.0) as mcp_srv, ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': mcp_srv.url}})
        install_mcp_agent(fx, 'mcp-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            evs = []
            holder = {}

            def run_turn():
                with send_turn(server, 'Slow MCP call', agent='mcp-agent', token=fx.token) as (_, resp):
                    holder['sid'] = resp.headers['X-Session-ID']
                    holder['rid'] = resp.headers['X-Response-ID']
                    evs.extend(sse_dicts(resp))

            t = threading.Thread(target=run_turn, daemon=True)
            t.start()
            assert mcp_srv.call_entered.wait(8), 'MCP server never received slow call'

            # GET /v1/sessions must respond immediately (<< 6s)!
            t0 = time.monotonic()
            st_code, _ = http_json('GET', f'{server.url}/v1/sessions', fx.token)
            elapsed = time.monotonic() - t0
            assert st_code == 200 and elapsed < 1.0, (st_code, elapsed)

            # Stop must cancel the slow MCP call promptly (well before 6s)!
            t1 = time.monotonic()
            json_request(
                server, 'POST', f"/v1/responses/{holder['rid']}/cancel",
                payload={}, sid=holder['sid'], token=fx.token,
            )
            t.join(timeout=4.0)
            cancel_elapsed = time.monotonic() - t1
            assert not t.is_alive() and cancel_elapsed < 3.5, (t.is_alive(), cancel_elapsed)
            assert any(e['type'] == 'response.cancelled' for e in evs), evs
        finally:
            mcp_srv.call_release.set()
            stop_proc(proc, log_file)


def check_denied_mcp_policy_and_cleanup(binary: str):
    """Point 2: policy-denied servers are omitted from GET, rejected with 403 permission_error
    on PATCH, and dropped cleanly on later turns if previously persisted."""
    def handle(body, _idx):
        offered = set(tool_names(body))
        assert 'greeter__greet' not in offered, f'denied MCP server tool was exposed: {offered}'
        return 'DENIED_POLICY_OK'

    with FakeMcpHttpServer() as mcp_srv, ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': mcp_srv.url}})
        install_mcp_agent(fx, 'mcp-agent')

        # First create a session while greeter IS permitted and enable greeter on it.
        proc1, log1, server1 = launch_unpinned(fx, binary, ['--yolo', '--no-projects'], auth=True)
        try:
            with send_turn(server1, 'Init session', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                evs0 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs0), evs0
            p_code, p_body = http_json('PATCH', f'{server1.url}/v1/sessions/{sid}/mcp', fx.token, {'enabled': ['greeter']})
            assert p_code == 200 and p_body.get('enabled') == ['greeter'], (p_code, p_body)
        finally:
            stop_proc(proc1, log1)

        # Now deny greeter in config.yaml and restart the server.
        fx.config.write_text(
            fx.config.read_text(encoding='utf-8') + 'mcp:\n  servers:\n    greeter:\n      agents: []\n',
            encoding='utf-8',
        )
        proc2, log2, server2 = launch_unpinned(fx, binary, ['--yolo', '--no-projects'], auth=True)
        try:
            # GET omits policy-denied greeter from servers and enabled.
            g_code, g_body = http_json('GET', f'{server2.url}/v1/sessions/{sid}/mcp', fx.token)
            assert g_code == 200, (g_code, g_body)
            assert not any(s['name'] == 'greeter' for s in g_body.get('servers', [])), g_body
            assert 'greeter' not in g_body.get('enabled', []), g_body

            # PATCH with denied server returns 403 permission_error!
            f_code, f_body = http_json('PATCH', f'{server2.url}/v1/sessions/{sid}/mcp', fx.token, {'enabled': ['greeter']})
            assert f_code == 403 and f_body.get('error', {}).get('type') == 'permission_error', (f_code, f_body)

            # A later turn in that previously-enabled session succeeds and drops greeter cleanly!
            with send_turn(server2, 'Continue after policy denial', sid=sid, token=fx.token) as (_, resp):
                evs1 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs1), evs1
            assert 'DENIED_POLICY_OK' in text_of(evs1), evs1

            # Fresh agent with `mcp: [{name: greeter}]` also succeeds with greeter dropped.
            with send_turn(server2, 'Try greeter', agent='mcp-agent', token=fx.token) as (_, resp):
                evs2 = sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs2), evs2
            assert 'DENIED_POLICY_OK' in text_of(evs2), evs2
            assert mcp_srv.calls == [], f'denied MCP server was invoked: {mcp_srv.calls}'
        finally:
            stop_proc(proc2, log2)


def check_slow_mcp_init_nonblocking_and_cancellable(binary: str):
    """Point 1 (startup): a slow MCP server startup must NOT freeze GET /v1/sessions, and Stop cancels it."""
    def handle(body, _idx):
        return 'SHOULD_NOT_REACH_MODEL'

    with FakeMcpHttpServer(init_delay=6.0) as mcp_srv, ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': mcp_srv.url}})
        install_mcp_agent(fx, 'mcp-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            evs = []
            holder = {}

            def run_turn():
                with send_turn(server, 'Slow MCP init', agent='mcp-agent', token=fx.token) as (_, resp):
                    holder['sid'] = resp.headers['X-Session-ID']
                    holder['rid'] = resp.headers['X-Response-ID']
                    evs.extend(sse_dicts(resp))

            t = threading.Thread(target=run_turn, daemon=True)
            t.start()
            assert mcp_srv.init_entered.wait(8), 'MCP server never received initialize'

            t0 = time.monotonic()
            st_code, _ = http_json('GET', f'{server.url}/v1/sessions', fx.token)
            elapsed = time.monotonic() - t0
            assert st_code == 200 and elapsed < 1.0, (st_code, elapsed)

            if 'rid' in holder:
                t1 = time.monotonic()
                json_request(
                    server, 'POST', f"/v1/responses/{holder['rid']}/cancel",
                    payload={}, sid=holder['sid'], token=fx.token,
                )
                t.join(timeout=4.0)
                cancel_elapsed = time.monotonic() - t1
                assert not t.is_alive() and cancel_elapsed < 3.5, (t.is_alive(), cancel_elapsed)
                assert any(e['type'] == 'response.cancelled' for e in evs), evs
            else:
                mcp_srv.init_release.set()
                t.join(timeout=6.0)
                assert not t.is_alive()
        finally:
            mcp_srv.init_release.set()
            stop_proc(proc, log_file)


def check_unreachable_mcp_error_no_secrets(binary: str):
    """When an MCP server is not running, return 400 with server name and reason,
    without leaking headers/credentials, and without consuming client_message_id or uploads."""
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    dead_port = probe.getsockname()[1]
    probe.close()

    secret_token = 'SECRET_MCP_HEADER_TOKEN_9481'
    secret_env = 'SECRET_MCP_ENV_VAL_7312'

    with ScriptedProvider(lambda b, i: 'RESEND_AFTER_FIX_OK') as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        write_mcp_json(fx, {
            'greeter': {
                'type': 'http',
                'url': f'http://127.0.0.1:{dead_port}/mcp',
                'headers': {'Authorization': f'Bearer {secret_token}'},
                'env': {'API_KEY': secret_env},
            },
        })
        install_mcp_agent(fx, 'mcp-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            same_cid = 'mcp-retry-' + secrets.token_hex(6)
            req_body = json.dumps({
                'stream': True,
                'include_server_tools': True,
                'agent': 'mcp-agent',
                'client_message_id': same_cid,
                'input': [{'type': 'message', 'role': 'user', 'content': 'Call dead MCP', 'client_message_id': same_cid}],
            }).encode()
            headers = {
                'Authorization': f'Bearer {fx.token}',
                'Content-Type': 'application/json',
                'Idempotency-Key': same_cid,
                'X-Term-LLM-UI-Version': '1',
            }
            req = urllib.request.Request(f'{server.url}/v1/responses', data=req_body, method='POST', headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    status, raw = resp.status, resp.read().decode('utf-8', errors='replace')
            except urllib.error.HTTPError as exc:
                status, raw = exc.code, exc.read().decode('utf-8', errors='replace')
            assert status == 400, (status, raw)
            body = json.loads(raw)
            err = body.get('error', {})
            assert err.get('type') == 'invalid_request_error', body
            msg = err.get('message', '')
            assert 'MCP servers failed to start:' in msg, body
            assert 'greeter (' in msg and ')' in msg.split('greeter (', 1)[1], body
            reason = msg.split('greeter (', 1)[1].split(')', 1)[0].strip()
            assert reason, body
            assert secret_token not in raw, f'secret header leaked: {raw}'
            assert secret_env not in raw, f'secret env leaked: {raw}'
            assert 'Authorization' not in raw, f'header name leaked: {raw}'
            assert peer.requests == [], f'provider called despite failed MCP startup: {peer.requests}'

            # Fix config and resend with the EXACT SAME client_message_id and Idempotency-Key -> 200 OK!
            write_mcp_json(fx, {})
            req2 = urllib.request.Request(f'{server.url}/v1/responses', data=req_body, method='POST', headers=headers)
            with urllib.request.urlopen(req2, timeout=15) as resp2:
                assert resp2.status == 200, resp2.status
                evs2 = sse_dicts(resp2)
            assert any(e['type'] == 'response.completed' for e in evs2), evs2
            assert 'RESEND_AFTER_FIX_OK' in text_of(evs2), evs2
        finally:
            stop_proc(proc, log_file)

    # Also verify an attached upload survives a failed MCP start and succeeds on retry with the same IDs.
    with ScriptedProvider(lambda b, i: 'UPLOAD_RETRY_OK') as peer, Fixture(enabled=('read_file',)) as fx:
        data_dir = Path(fx.env['XDG_DATA_HOME']) / 'term-llm'
        data_dir.mkdir(parents=True, exist_ok=True)
        fx.config.write_text(
            f'default_provider: ollama\n'
            f'provider_discovery: config\n'
            f'sessions:\n'
            f'  enabled: true\n'
            f'  path: {data_dir / "sessions.db"}\n'
            f'providers:\n'
            f'  ollama:\n'
            f'    type: openai_compatible\n'
            f'    model: test-model\n'
            f'    base_url: {peer.url}/v1\n'
            f'    api_key: fixture-key\n',
            encoding='utf-8',
        )
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': f'http://127.0.0.1:{dead_port}/mcp'}})
        install_mcp_agent(fx, 'mcp-agent')
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--agent', 'mcp-agent', '--approval', 'prompt', '--no-projects'], auth=True,
        )
        try:
            up_req = urllib.request.Request(
                f'{server.url}/uploads',
                data=b'ATTACHMENT_SURVIVES_MCP_400',
                method='POST',
                headers={
                    'Authorization': f'Bearer {fx.token}',
                    'Content-Type': 'text/plain',
                    'X-Term-LLM-Upload-Filename': 'note.txt',
                },
            )
            try:
                with urllib.request.urlopen(up_req, timeout=10) as uresp:
                    upload_id = json.loads(uresp.read().decode())['upload_id']
            except urllib.error.HTTPError as exc:
                # Go does not mount /uploads without --uploads; only assert when /uploads is available.
                assert exc.code in (404, 405), (exc.code, exc.read())
                return
            cid = 'mcp-upl-' + secrets.token_hex(6)
            req_body = json.dumps({
                'stream': True,
                'include_server_tools': True,
                'agent': 'mcp-agent',
                'client_message_id': cid,
                'input': [{
                    'type': 'message', 'role': 'user', 'client_message_id': cid,
                    'content': [
                        {'type': 'input_upload', 'upload_id': upload_id},
                        {'type': 'input_text', 'text': 'Inspect attachment'},
                    ],
                }],
            }).encode()
            headers = {
                'Authorization': f'Bearer {fx.token}',
                'Content-Type': 'application/json',
                'Idempotency-Key': cid,
                'X-Term-LLM-UI-Version': '1',
            }
            r1 = urllib.request.Request(f'{server.url}/v1/responses', data=req_body, method='POST', headers=headers)
            try:
                with urllib.request.urlopen(r1, timeout=15) as resp1:
                    s1 = resp1.status
            except urllib.error.HTTPError as exc:
                s1 = exc.code
            assert s1 == 400, s1

            write_mcp_json(fx, {})
            r2 = urllib.request.Request(f'{server.url}/v1/responses', data=req_body, method='POST', headers=headers)
            with urllib.request.urlopen(r2, timeout=15) as resp2:
                assert resp2.status == 200, resp2.status
                evs = sse_dicts(resp2)
            assert any(e['type'] == 'response.completed' for e in evs), evs
            assert 'ATTACHMENT_SURVIVES_MCP_400' in json.dumps(peer.requests[-1]), peer.requests[-1]
        finally:
            stop_proc(proc, log_file)


def main():
    binary = sys.argv[1]
    check_agent_session_and_restart_persistence(binary)
    check_slow_mcp_nonblocking_and_cancellable(binary)
    check_slow_mcp_init_nonblocking_and_cancellable(binary)
    check_denied_mcp_policy_and_cleanup(binary)
    check_unreachable_mcp_error_no_secrets(binary)
    print('PASS: test_web_mcp')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        raise
