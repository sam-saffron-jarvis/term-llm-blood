#!/usr/bin/env python3
"""serve web --approval, --auto, --yolo, and Guardian LLM review (allow, deny, fallback)."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
from urllib.parse import urlsplit

from web_agent_fixture import Fixture, MODEL, SYSTEM, receipt, tool_call, tool_names
from test_web_agent_controls import events, finish, json_request, request, start, text_of, until_prompt


ALLOW_VERDICT = json.dumps({
    'outcome': 'allow',
    'risk_level': 'low',
    'user_authorization': 'high',
    'rationale': 'User asked for this workspace action.',
})
DENY_VERDICT = json.dumps({
    'outcome': 'deny',
    'risk_level': 'high',
    'user_authorization': 'unknown',
    'rationale': 'Blocked by fixture guardian.',
})


class GuardianPeer:
    def __init__(self, verdicts):
        self.verdicts = list(verdicts)
        self.requests = []
        self._lock = threading.Lock()
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                size = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(size))
                with peer._lock:
                    idx = len(peer.requests)
                    peer.requests.append(body)
                    verdict = peer.verdicts[idx] if idx < len(peer.verdicts) else DENY_VERDICT
                model = body.get('model', 'judge')
                chunks = [
                    'data: ' + json.dumps({
                        'id': f'guard-{idx}',
                        'object': 'chat.completion.chunk',
                        'created': 1700000000,
                        'model': model,
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': verdict}, 'finish_reason': None}],
                    }) + '\n\n',
                    'data: ' + json.dumps({
                        'id': f'guard-{idx}',
                        'object': 'chat.completion.chunk',
                        'created': 1700000000,
                        'model': model,
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                    }) + '\n\n',
                    'data: [DONE]\n\n',
                ]
                raw = ''.join(chunks).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.025,), daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._thread.join(timeout=3)
        self._server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def serve_with_flags(fx, binary, extra_flags):
    """Start serve web using custom approval flags (without hardcoded --approval prompt)."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = '/chat'
    args = [
        str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
        '--base-path', base, '--no-search', '--auth', 'bearer', '--token', fx.token,
        '--agent', fx.agent, *extra_flags,
    ]
    log_path = fx.root / f'serve-custom-{port}.log'
    log_file = log_path.open('wb')
    proc = subprocess.Popen(args, cwd=fx.workspace, env=fx.env,
                            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT)
    import time
    from types import SimpleNamespace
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
        log_path.read_text(errors='replace')[-1500:].replace(fx.token, '[token]'),
    )
    origin = f'http://127.0.0.1:{port}'
    return proc, log_file, SimpleNamespace(port=port, origin=origin, base=base, url=origin + base, token=fx.token)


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


def check_yolo(binary):
    marker = 'yolo-' + secrets.token_hex(5) + '.txt'
    token = 'val-' + secrets.token_hex(6)

    def peer(body, index):
        assert tool_names(body) == {'read_file', 'write_file', 'shell'}, tool_names(body)
        if index == 0:
            return tool_call('y1', 'write_file', {'path': marker, 'content': token + '\n'})
        if index == 1:
            receipt(body['messages'], 'y1', 'write_file', {'path': marker, 'content': token + '\n'})
            return tool_call('y2', 'shell', {'command': f'cat {marker}'})
        out = receipt(body['messages'], 'y2', 'shell', {'command': f'cat {marker}'})
        assert token in out, out
        return f'Yolo ran: {token}.'

    with Fixture(peer, enabled=('read_file', 'write_file', 'shell')) as fx:
        proc, log_file, server = serve_with_flags(fx, binary, ['--yolo'])
        try:
            with request(server, 'GET', '/', token=fx.token) as (_, resp):
                html = resp.read().decode('utf-8')
            assert 'TERM_LLM_APPROVAL_MODE="yolo"' in html, html
            assert 'TERM_LLM_APPROVALS_ENABLED=false' in html, html

            with start(server, 'Write and cat in yolo mode.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                done = finish(events(resp), 'response.completed')
            assert all(ev['type'] != 'response.approval.prompt' for ev in done), done
            assert text_of(done) == f'Yolo ran: {token}.'
            assert (fx.workspace / marker).read_text(encoding='utf-8').strip() == token

            # Go returns 404 on /runtime/approvals for a yolo launch.
            json_request(server, 'GET', f'/v1/sessions/{sid}/runtime/approvals', status=404, sid=sid, token=fx.token)
            state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
            assert state['approval_policy']['default_mode'] == 'yolo', state
            assert state['approval_policy']['effective_mode'] == 'yolo', state
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def check_auto_guardian(binary):
    allowed_file = 'guard-ok-' + secrets.token_hex(4) + '.txt'
    denied_file = 'guard-bad-' + secrets.token_hex(4) + '.txt'
    payload_val = 'safe-' + secrets.token_hex(5)

    def peer(body, index):
        assert tool_names(body) == {'read_file', 'write_file', 'shell'}, tool_names(body)
        if index == 0:
            return tool_call('g1', 'write_file', {'path': allowed_file, 'content': payload_val + '\n'})
        if index == 1:
            out = receipt(body['messages'], 'g1', 'write_file', {'path': allowed_file, 'content': payload_val + '\n'})
            assert 'denied' not in out.lower(), out
            return tool_call('g2', 'shell', {'command': f'echo pwn > {denied_file}'})
        out = receipt(body['messages'], 'g2', 'shell', {'command': f'echo pwn > {denied_file}'})
        assert 'PERMISSION_DENIED' in out and 'Blocked by fixture guardian' in out, out
        return 'Guardian allowed write and denied shell.'

    with GuardianPeer([ALLOW_VERDICT, DENY_VERDICT]) as guard_peer:
        extra_cfg = (
            'guardian:\n'
            '  provider: judge\n'
            '  model: judge-model\n'
            '  timeout_seconds: 5\n'
        )
        with Fixture(peer, enabled=('read_file', 'write_file', 'shell'), config_extra=extra_cfg) as fx:
            # Add the separate local Guardian reviewer provider to config.yaml.
            cfg_text = fx.config.read_text(encoding='utf-8').replace(
                'providers:\n',
                (
                    'providers:\n'
                    '  judge:\n'
                    '    type: openai_compatible\n'
                    '    model: judge-model\n'
                    f'    base_url: {guard_peer.url}/v1\n'
                    '    api_key: judge-fixture\n'
                ),
                1,
            )
            fx.config.write_text(cfg_text, encoding='utf-8')
            # Omit --approval to verify serve defaults to auto with Guardian.
            proc, log_file, server = serve_with_flags(fx, binary, [])
            try:
                with start(server, f'Create {allowed_file} with safe content.', agent=fx.agent, token=fx.token) as (_, resp):
                    sid = resp.headers['X-Session-ID']
                    done = finish(events(resp), 'response.completed')
                assert all(ev['type'] != 'response.approval.prompt' for ev in done), done
                assert text_of(done) == 'Guardian allowed write and denied shell.'
                assert (fx.workspace / allowed_file).read_text(encoding='utf-8').strip() == payload_val
                assert not (fx.workspace / denied_file).exists(), 'guardian-denied shell executed!'
                assert len(guard_peer.requests) == 2, len(guard_peer.requests)
                assert allowed_file in json.dumps(guard_peer.requests[0])
                assert denied_file in json.dumps(guard_peer.requests[1])

                state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
                assert state['approval_policy']['default_mode'] == 'auto', state
                assert state['approval_policy']['effective_mode'] == 'auto', state
                assert state['approval_policy']['guardian_available'] is True, state
            finally:
                stop_proc(proc, log_file)
            fx.assert_clean()


def check_auto_fallback_to_prompt(binary):
    target = 'fallback-' + secrets.token_hex(4) + '.txt'

    def peer(body, index):
        if index == 0:
            return tool_call('f1', 'write_file', {'path': target, 'content': 'no\n'})
        out = receipt(body['messages'], 'f1', 'write_file', {'path': target, 'content': 'no\n'})
        assert 'denied' in out.lower(), out
        return 'Denied in fallback prompt mode.'

    extra_cfg = 'guardian:\n  provider: absent\n  model: none\n'
    with Fixture(peer, enabled=('read_file', 'write_file'), config_extra=extra_cfg) as fx:
        proc, log_file, server = serve_with_flags(fx, binary, ['--auto'])
        try:
            with start(server, 'Try writing a file.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid = resp.headers['X-Response-ID']
                stream = events(resp)
                prompt = until_prompt(stream)
                assert prompt['is_write'] is True, prompt
                state = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
                assert state['approval_policy']['default_mode'] == 'auto', state
                assert state['approval_policy']['effective_mode'] == 'prompt', state
                assert state['approval_policy']['guardian_available'] is False, state
                choices = {item['choice']: item['index'] for item in prompt['options']}
                json_request(server, 'POST', f'/v1/sessions/{sid}/approval', sid=sid, token=fx.token, payload={
                    'approval_id': prompt['approval_id'],
                    'response_id': rid,
                    'choice': choices['deny'],
                    'resume_auto': False,
                })
                done = finish(stream, 'response.completed')
            assert text_of(done) == 'Denied in fallback prompt mode.'
            assert not (fx.workspace / target).exists(), 'denied write happened in fallback prompt mode'
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def check_flag_conflicts(binary):
    for bad in (
        ['serve', 'web', '--auto', '--yolo', '--no-auth'],
        ['serve', 'web', '--approval', 'prompt', '--auto', '--no-auth'],
        ['serve', 'web', '--yolo=false', '--no-auth'],
        ['serve', 'web', '--auto=false', '--no-auth'],
    ):
        proc = subprocess.run([str(binary), *bad], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        assert proc.returncode != 0, (bad, proc.returncode, proc.stderr)


if __name__ == '__main__':
    bin_path = Path(sys.argv[1])
    check_flag_conflicts(bin_path)
    check_yolo(bin_path)
    check_auto_guardian(bin_path)
    check_auto_fallback_to_prompt(bin_path)
    print('OK: serve web --approval, --auto, --yolo, Guardian allow/deny, and prompt fallback')
