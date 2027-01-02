#!/usr/bin/env python3
"""Task 8c: MCP servers in serve web agent turns (agent.yaml mcp:, /v1/sessions/:id/mcp, tool execution)."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import read_sse_dicts, send_turn


class FakeMcpHttpServer:
    """Minimal loopback Streamable HTTP MCP server."""

    def __init__(self):
        self.calls = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def _send_json(self, code, payload):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                msg = json.loads(self.rfile.read(size))
                method = msg.get('method', '')
                req_id = msg.get('id')
                if method == 'initialize':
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
                    self.send_response(202)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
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


def check_agent_and_session_mcp(binary: str):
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
            # Draft-enabled developer turn
            assert 'greeter__greet' in offered, f'draft-enabled greeter__greet missing: {offered}'
            return ('tool', 'mcp_call_2', 'greeter__greet', {'name': 'Draft'})
        if step['n'] == 4:
            tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
            assert any('hi Draft from mcp' in r for r in tool_results), tool_results
            return 'DRAFT_MCP_OK'
        # Turn after disabling greeter via PATCH /v1/sessions/<sid>/mcp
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
            # 1. Agent with `mcp: [{name: greeter}]` starts greeter and executes greeter__greet without local approval.
            with send_turn(server, 'Greet Sam', agent='mcp-agent', token=fx.token) as (_, resp):
                sid1 = resp.headers['X-Session-ID']
                evs1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs1), evs1
            assert 'MCP_GREET_OK' in text_of(evs1), evs1
            assert mcp_srv.calls == [('greet', {'name': 'Sam'})], mcp_srv.calls

            # GET /v1/sessions/<sid1>/mcp reflects greeter configured & enabled.
            code, state = http_json('GET', f'{server.url}/v1/sessions/{sid1}/mcp', fx.token)
            assert code == 200, (code, state)
            assert state.get('enabled') == ['greeter'], state
            assert any(s['name'] == 'greeter' and s['enabled'] for s in state.get('servers', [])), state

            # 2. Draft MCP selection: unknown server returns 400; valid server promotes onto new session!
            bad_code, bad_body = http_json('PATCH', f'{server.url}/v1/sessions/draft_abc/mcp', fx.token, {'enabled': ['nope']})
            assert bad_code == 400 and 'not configured' in json.dumps(bad_body), (bad_code, bad_body)

            ok_code, ok_body = http_json('PATCH', f'{server.url}/v1/sessions/draft_abc/mcp', fx.token, {'enabled': ['greeter']})
            assert ok_code == 200 and ok_body.get('enabled') == ['greeter'], (ok_code, ok_body)

            # Send Turn 1 for developer with draft_id=draft_abc
            req_body = json.dumps({
                'stream': True,
                'agent': 'developer',
                'draft_id': 'draft_abc',
                'input': [{'type': 'message', 'role': 'user', 'content': 'Greet Draft'}],
            }).encode()
            req = urllib.request.Request(
                f'{server.url}/v1/responses',
                data=req_body,
                method='POST',
                headers={'Authorization': f'Bearer {fx.token}', 'Content-Type': 'application/json'},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sid2 = resp.headers['X-Session-ID']
                evs2 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs2), evs2
            assert 'DRAFT_MCP_OK' in text_of(evs2), evs2
            assert ('greet', {'name': 'Draft'}) in mcp_srv.calls, mcp_srv.calls

            # 3. Disable greeter via PATCH /v1/sessions/<sid2>/mcp and verify Turn 2 does NOT offer greeter__greet.
            dis_code, dis_body = http_json('PATCH', f'{server.url}/v1/sessions/{sid2}/mcp', fx.token, {'enabled': []})
            assert dis_code == 200 and dis_body.get('enabled') == [], (dis_code, dis_body)

            with send_turn(server, 'Now without MCP', sid=sid2, token=fx.token) as (_, resp):
                evs3 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs3), evs3
            assert 'DISABLED_MCP_OK' in text_of(evs3), evs3
        finally:
            stop_proc(proc, log_file)


def check_denied_mcp_policy(binary: str):
    def handle(body, _idx):
        offered = set(tool_names(body))
        assert 'greeter__greet' not in offered, f'denied MCP server tool was exposed: {offered}'
        return 'DENIED_POLICY_OK'

    with FakeMcpHttpServer() as mcp_srv, ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        # Deny greeter via config.yaml MCP policy (same mechanism as ask/mcp).
        fx.config.write_text(
            fx.config.read_text(encoding='utf-8') + 'mcp:\n  servers:\n    greeter:\n      agents: []\n',
            encoding='utf-8',
        )
        write_mcp_json(fx, {'greeter': {'type': 'http', 'url': mcp_srv.url}})
        install_mcp_agent(fx, 'mcp-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Try greeter', agent='mcp-agent', token=fx.token) as (_, resp):
                evs = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs), evs
            assert 'DENIED_POLICY_OK' in text_of(evs), evs
            assert mcp_srv.calls == [], f'denied MCP server was invoked: {mcp_srv.calls}'
        finally:
            stop_proc(proc, log_file)


def main():
    binary = sys.argv[1]
    check_agent_and_session_mcp(binary)
    check_denied_mcp_policy(binary)
    print('PASS: test_web_mcp')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        raise
