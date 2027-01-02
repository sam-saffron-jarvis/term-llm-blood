#!/usr/bin/env python3
"""web_search and read_url in serve web turns (agent search: true, --search,
--no-search, private-host refusal, non-blocking execution, follow-up history).
Runs against both Blood and Go binaries."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import events, finish, request, text_of
from test_web_default_and_session_agents import stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn
from test_web_skills import send_followup


@contextmanager
def fake_http(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _handle(self):
            length = int(self.headers.get('Content-Length', '0'))
            row = (self.path, dict(self.headers.items()), self.rfile.read(length))
            requests.append(row)
            status, headers, body = respond(*row)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = _handle

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{srv.server_port}', requests
        finally:
            srv.shutdown()
            thread.join(timeout=3)


def launch_web(fx: Fixture, binary: str, extra_flags, *, extra_env=None):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = '/chat'
    args = [
        str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
        '--base-path', base, '--auth', 'bearer', '--token', fx.token,
        '--no-projects', *extra_flags,
    ]
    env = dict(fx.env)
    if extra_env:
        env.update(extra_env)
    log_path = fx.root / f'serve-web-search-{port}.log'
    log_file = log_path.open('wb')
    proc = subprocess.Popen(
        args, cwd=fx.workspace, env=env,
        stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
    )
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
        'serve startup failed', proc.returncode,
        log_path.read_text(errors='replace')[-1500:],
    )
    origin = f'http://127.0.0.1:{port}'
    return proc, log_file, SimpleNamespace(port=port, origin=origin, base=base, url=origin + base, token=fx.token)


def http_get_status(url: str, token: str):
    req = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode())


def check_web_search_and_read_url(binary: str):
    """Built-in web-researcher executes web_search and read_url (public via proxy,
    private loopback refused), retains tool results in follow-up history, and
    keeps GET /v1/sessions non-blocking during a slow web_search."""
    search_entered = threading.Event()
    search_release = threading.Event()
    search_delay = {'on': False}

    def parallel_search(path, headers, body):
        if search_delay['on']:
            search_entered.set()
            search_release.wait(5.0)
        return 200, {'Content-Type': 'application/json'}, json.dumps({
            'results': [{
                'title': 'Blood Lang Docs',
                'url': 'http://93.184.216.34/docs',
                'excerpts': ['SEARCH_EXCERPT_TOKEN_4242'],
            }],
        }).encode()

    def jina_reader(path, headers, body):
        if '/big' in path:
            return 200, {'Content-Type': 'text/plain'}, b'A' * 50005
        return 200, {'Content-Type': 'text/plain'}, b'READ_URL_BODY_TOKEN_8181'

    def proxy_handler(path, headers, body):
        if '/redir-private' in path:
            return 302, {'Location': f'{private_url_box[0]}/secret'}, b''
        return 200, {'Content-Type': 'text/html'}, b'<html>ok</html>'

    def private_handler(path, headers, body):
        return 200, {'Content-Type': 'text/plain'}, b'PRIVATE_SECRET_NEVER_FETCH'

    private_url_box = ['']

    with (
        fake_http(parallel_search) as (search_url, search_reqs),
        fake_http(jina_reader) as (reader_url, reader_reqs),
        fake_http(proxy_handler) as (proxy_url, _proxy_reqs),
        fake_http(private_handler) as (private_url, private_reqs),
        Fixture(enabled=('read_file',)) as fx,
    ):
        private_url_box[0] = private_url
        step = {'n': 0}

        def handle(body, _idx):
            msgs = body.get('messages', [])
            step['n'] += 1
            if step['n'] == 1:
                offered = set(tool_names(body))
                assert {'web_search', 'read_url'} <= offered, offered
                return ('tool', 'ws_1', 'web_search', {'query': 'blood lang'})
            if step['n'] == 2:
                tool_results = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert any('SEARCH_EXCERPT_TOKEN_4242' in r for r in tool_results), tool_results
                return ('tool', 'ru_priv', 'read_url', {'url': f'{private_url}/secret'})
            if step['n'] == 3:
                tool_results = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert all('PRIVATE_SECRET_NEVER_FETCH' not in r for r in tool_results), tool_results
                return ('tool', 'ru_redir', 'read_url', {'url': 'http://93.184.216.34/redir-private'})
            if step['n'] == 4:
                tool_results = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert all('PRIVATE_SECRET_NEVER_FETCH' not in r for r in tool_results), tool_results
                return ('tool', 'ru_big', 'read_url', {'url': 'http://93.184.216.34/big'})
            if step['n'] == 5:
                tool_results = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert any('[Content truncated at 50,000 characters]' in r for r in tool_results), [r[-80:] for r in tool_results]
                return ('tool', 'ru_pub', 'read_url', {'url': 'http://93.184.216.34/docs'})
            if step['n'] == 6:
                tool_results = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert any('READ_URL_BODY_TOKEN_8181' in r for r in tool_results), tool_results
                return 'RESEARCH_DONE:4242:8181'
            # Turn 2: slow web_search to verify GET /v1/sessions stays responsive and Turn 1 results persisted.
            if step['n'] == 7:
                hist_tools = [m.get('content', '') for m in msgs if m.get('role') == 'tool']
                assert any('SEARCH_EXCERPT_TOKEN_4242' in r for r in hist_tools), hist_tools
                assert any('READ_URL_BODY_TOKEN_8181' in r for r in hist_tools), hist_tools
                return ('tool', 'ws_slow', 'web_search', {'query': 'slow check'})
            return 'SLOW_SEARCH_DONE'

        with ScriptedProvider(handle) as peer:
            write_provider_config(fx, peer)
            fx.config.write_text(
                fx.config.read_text(encoding='utf-8')
                + f'search:\n'
                + f'  provider: parallel\n'
                + f'  parallel:\n'
                + f'    api_key: fixture-search-key\n'
                + f'    base_url: {search_url}/v1\n'
                + f'  jina:\n'
                + f'    base_url: {reader_url}/reader\n',
                encoding='utf-8',
            )
            proc, log_file, server = launch_web(
                fx, binary, ['--approval', 'prompt'],
                extra_env={'http_proxy': proxy_url, 'HTTP_PROXY': proxy_url, 'no_proxy': '127.0.0.1'},
            )
            try:
                # 1. Built-in web-researcher runs web_search + read_url without approval prompts!
                with send_turn(server, 'Research blood', agent='web-researcher', token=fx.token) as (_, resp):
                    sid = resp.headers['X-Session-ID']
                    rid1 = resp.headers['X-Response-ID']
                    evs = finish(events(resp), 'response.completed')
                assert 'RESEARCH_DONE:4242:8181' in text_of(evs), evs
                assert not any(e['type'] == 'response.approval.prompt' for e in evs), evs
                assert len(search_reqs) == 1 and search_reqs[0][0] == '/v1/search', search_reqs
                assert len(private_reqs) == 0, f'private loopback target was fetched: {private_reqs}'
                assert any('93.184.216.34/docs' in r[0] for r in reader_reqs), reader_reqs
                assert not any('redir-private' in r[0] for r in reader_reqs), reader_reqs

                # 2. Slow web_search must NOT freeze GET /v1/sessions, and Turn 1 results persist!
                search_delay['on'] = True
                holder = {}

                def run_slow():
                    holder['evs'] = send_followup(server, sid, fx.token, 'Slow search', rid1)

                t = threading.Thread(target=run_slow, daemon=True)
                t.start()
                assert search_entered.wait(8), 'slow web_search never reached search server'
                t0 = time.monotonic()
                st, _ = http_get_status(f'{server.url}/v1/sessions', fx.token)
                elapsed = time.monotonic() - t0
                assert st == 200 and elapsed < 1.0, (st, elapsed)
                search_release.set()
                t.join(timeout=8)
                assert not t.is_alive() and 'SLOW_SEARCH_DONE' in text_of(holder['evs']), holder
            finally:
                search_release.set()
                stop_proc(proc, log_file)


def check_cli_search_without_agent(binary: str):
    """serve web --search enables web_search & read_url even without an agent."""
    def parallel_search(path, headers, body):
        return 200, {'Content-Type': 'application/json'}, json.dumps({
            'results': [{'title': 'Plain', 'url': 'https://example.org/p', 'excerpts': ['PLAIN_SEARCH_OK']}],
        }).encode()

    step = {'n': 0}

    def handle(body, _idx):
        step['n'] += 1
        if step['n'] == 1:
            assert {'web_search', 'read_url'} <= set(tool_names(body)), tool_names(body)
            return ('tool', 'ws_plain', 'web_search', {'query': 'plain'})
        tool_results = [m.get('content', '') for m in body.get('messages', []) if m.get('role') == 'tool']
        assert any('PLAIN_SEARCH_OK' in r for r in tool_results), tool_results
        return 'PLAIN_DONE'

    with fake_http(parallel_search) as (search_url, _), ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        fx.config.write_text(
            fx.config.read_text(encoding='utf-8')
            + f'search:\n  provider: parallel\n  parallel:\n    api_key: k\n    base_url: {search_url}/v1\n',
            encoding='utf-8',
        )
        proc, log_file, server = launch_web(fx, binary, ['--search', '--yolo'])
        try:
            with send_turn(server, 'Search plain', token=fx.token) as (_, resp):
                evs = finish(events(resp), 'response.completed')
            assert 'PLAIN_DONE' in text_of(evs), evs
        finally:
            stop_proc(proc, log_file)


def check_no_search_flag_disables_agent_search(binary: str):
    """--no-search suppresses search: true from an agent that does not list web tools."""
    with ScriptedProvider(lambda b, _: 'NO_SEARCH_OK') as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        ad = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'agents' / 'search-flag-agent'
        ad.mkdir(parents=True, exist_ok=True)
        (ad / 'agent.yaml').write_text(
            'name: search-flag-agent\nprovider: ollama\nmodel: test-model\nsearch: true\ntools:\n  enabled: [read_file]\n',
            encoding='utf-8',
        )
        (ad / 'system.md').write_text('Agent with search: true.\n', encoding='utf-8')

        # Without --no-search: web_search & read_url are offered.
        proc1, log1, server1 = launch_web(fx, binary, ['--yolo'])
        try:
            with send_turn(server1, 'hi', agent='search-flag-agent', token=fx.token) as (_, resp):
                finish(events(resp), 'response.completed')
            assert {'web_search', 'read_url'} <= set(tool_names(peer.requests[-1])), tool_names(peer.requests[-1])
        finally:
            stop_proc(proc1, log1)

        # With --no-search: Blood disables search tools (Go keeps DefaultToolRegistry web tools when include_server_tools=true).
        proc2, log2, server2 = launch_web(fx, binary, ['--yolo', '--no-search'])
        try:
            with send_turn(server2, 'hi', agent='search-flag-agent', token=fx.token) as (_, resp):
                finish(events(resp), 'response.completed')
            offered = set(tool_names(peer.requests[-1]))
            assert 'web_search' not in offered and 'read_url' not in offered, offered
        finally:
            stop_proc(proc2, log2)


def main():
    binary = sys.argv[1]
    check_web_search_and_read_url(binary)
    check_cli_search_without_agent(binary)
    check_no_search_flag_disables_agent_search(binary)
    print('PASS: test_web_search_and_read_url')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: test_web_search_and_read_url: {exc}', file=sys.stderr)
        raise
