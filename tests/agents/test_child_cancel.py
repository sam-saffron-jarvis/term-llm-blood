#!/usr/bin/env python3
"""Cancel a live ordinary child while its provider request is held open.

Usage: python3 -B tests/agents/test_child_cancel.py ./term-llm

The real chat executable runs under a PTY against a synthetic loopback
OpenAI-compatible server. An approved spawn_agent with ``wait: 0`` returns a
running child ID immediately. The test holds the child's HTTP request open
until the parent cancels by that emitted ID, verifies that collection reports
the truthful terminal cancelled state, and only then releases a late success
reply from the server. Cancelling the terminal child again must be idempotent,
the parent must finish normally, and no new generation or extra child request
may be launched implicitly. Cleanup signals only this test's own PTY session.
"""

import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import socket
import struct
import sys
import tempfile
import termios
import threading
import time
import traceback

from ask_driver import encode, tool


USER_PROMPT = "Start a cancellable child and stop it."
CHILD_PROMPT = "Hold this provider request open."
PARENT_SURVIVED = "PARENT_SURVIVED_AFTER_CANCEL"
LATE_CHILD_SUCCESS = "LATE_CHILD_SUCCESS_MUST_NOT_COLLECT"
CONTROLS = ("spawn_agent", "wait_agent", "continue_agent", "cancel_agent", "list_agents")

_ESCAPE = re.compile(
    r'(?P<row>(?:\x1b\[|\x9b)[0-9;]*[Hf])'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*(?:[@-~]|$)'
    r'|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)'
    r'|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|$)'
    r'|\x1b[ -/]*(?:[0-~]|$)'
    r'|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)
_ALT_SCREEN = b'\x1b[?1049h'


def visible(raw):
    return _ESCAPE.sub(lambda match: '\n' if match.group('row') else '',
                       raw.decode(errors='replace'))


def tool_names(request):
    return {
        entry['function']['name']
        for entry in request.get('tools', [])
        if isinstance(entry, dict)
        and entry.get('type') == 'function'
        and isinstance(entry.get('function'), dict)
    }


def tool_packets(call_id, name, arguments):
    encoded = json.dumps(arguments, ensure_ascii=False)
    split = len(encoded) // 2
    return [
        encode(tool(id=call_id, name=name, arguments=encoded[:split])),
        encode({'choices': [{'index': 0, 'delta': {'tool_calls': [
            {'index': 0, 'function': {'arguments': encoded[split:]}}
        ]}, 'finish_reason': None}]}),
        encode({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}),
        b'data: [DONE]\n\n',
    ]


def text_packets(text):
    return [
        encode(text),
        encode({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}),
        b'data: [DONE]\n\n',
    ]


def decode(content, label):
    assert isinstance(content, str), (label, content)
    try:
        return json.loads(content)
    except ValueError as exc:
        raise AssertionError((label, 'tool result was not JSON', content[:500], exc))


class CancelChat:
    def __init__(self, binary, args=(), cols=120, rows=45):
        self.binary = binary
        self.args = tuple(args)
        self.size = cols, rows
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._offset = 0
        self._eof = False
        self._tmp = self.server = self._thread = None
        self.pid = self.fd = self.code = None
        self.raw = b''
        self.parent_requests = []
        self.child_requests = []
        self.calls = []
        self.errors = []
        self.parent_model = None
        self.spawn_row = None
        self.cancel_rows = []
        self.wait_rows = []
        self.list_rows = None
        self.agent_id = None
        self.run_id = None
        self.child_started = threading.Event()
        self.child_closed = threading.Event()
        self.release_child = threading.Event()
        self.late_done = threading.Event()
        self.child_closed_before_release = None
        self.late_write_ok = None

    def __enter__(self):
        owner = self

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def reply(self, packets):
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    for packet in packets:
                        self.wfile.write(f'{len(packet):x}\r\n'.encode() + packet + b'\r\n')
                        self.wfile.flush()
                    self.wfile.write(b'0\r\n\r\n')
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return False

            def do_POST(self):
                self.close_connection = True
                if self.path != '/v1/chat/completions':
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers['Content-Length'])
                    if length < 0:
                        raise ValueError('negative length')
                    request = json.loads(self.rfile.read(length))
                    if not isinstance(request, dict):
                        raise ValueError('request is not an object')
                    messages = request.get('messages') or []
                    last = messages[-1] if messages else {}
                    role = last.get('role')
                    if role == 'user':
                        users = [m.get('content') for m in messages if m.get('role') == 'user']
                        if any(isinstance(content, str) and CHILD_PROMPT in content
                               for content in users):
                            owner._child(request, self)
                        else:
                            owner._parent_initial(request, self)
                    elif role == 'tool':
                        owner._parent_tool(request, self)
                    else:
                        raise AssertionError(('unexpected provider request', role, request))
                except Exception:
                    owner.errors.append(traceback.format_exc())
                    try:
                        self.send_error(500)
                    except Exception:
                        pass

        self._tmp = tempfile.TemporaryDirectory(prefix='child-cancel-')
        self.root = Path(self._tmp.name)
        self.server = Server(('127.0.0.1', 0), Handler)
        config = self.root / '.config' / 'term-llm'
        config.mkdir(parents=True)
        (config / 'config.yaml').write_text(
            'default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n'
            f'    model: fixture\n    base_url: http://127.0.0.1:{self.server.server_port}/v1\n',
            encoding='utf-8')
        env = dict(PATH='/usr/bin:/bin', TERM='xterm-256color', COLORTERM='truecolor',
                   HOME=str(self.root), XDG_CONFIG_HOME=str(config.parent), LC_ALL='C.UTF-8',
                   SHELL='/bin/sh', TERM_LLM_SKIP_UPDATE_CHECK='1')
        argv = [str(self.binary), 'chat', *self.args]
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                self.server.server_close()
                os.chdir(self.root)
                self._set_size(0, *self.size)
                os.execve(self.binary, argv, env)
            finally:
                os._exit(127)
        self._thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        self._thread.start()
        self._ready()
        return self

    def __exit__(self, *_):
        self.release_child.set()
        self._stop.set()
        try:
            if self.pid and self.code is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    try:
                        os.kill(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                _, status = os.waitpid(self.pid, 0)
                self.code = os.waitstatus_to_exitcode(status)
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            if self._thread is not None and self._thread.ident is not None:
                self.server.shutdown()
                self._thread.join()
            if self.server is not None:
                self.server.server_close()
            if self._tmp is not None:
                self._tmp.cleanup()

    def _ready(self):
        deadline = time.monotonic() + 5
        while True:
            self.read(min(.025, max(0, deadline - time.monotonic())))
            _, entered, frame = self.raw.partition(_ALT_SCREEN)
            if entered and visible(frame).strip():
                return
            if self._eof or time.monotonic() >= deadline:
                raise AssertionError(('no initial chat paint', self.text[-900:]))

    @staticmethod
    def _set_size(fd, cols, rows):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def send(self, data):
        pending = memoryview(data.encode() if isinstance(data, str) else data)
        while pending:
            pending = pending[os.write(self.fd, pending):]

    def read(self, dt):
        deadline = time.monotonic() + dt
        while self.fd is not None and not self._eof:
            if not select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            self.raw += data
            self._eof = not data
            if time.monotonic() >= deadline:
                break

    @property
    def text(self):
        self.read(0)
        return visible(self.raw)

    def expect(self, text, timeout=5):
        deadline = time.monotonic() + timeout
        while True:
            history = self.text
            index = history.find(text, self._offset)
            if index >= 0:
                self._offset = index + len(text)
                return
            remaining = deadline - time.monotonic()
            if self._eof or remaining <= 0:
                raise AssertionError((text, history[-900:]))
            self.read(min(.025, remaining))

    def finish(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(('chat still running', self.text[-900:]))
            if self._eof:
                time.sleep(min(.004, remaining))
            else:
                self.read(min(.025, remaining))
        self.read(.025)
        return self.code

    def quit(self):
        self.send('/quit\r')
        return self.finish()

    def _send_call(self, handler, call_id, name, arguments):
        self.calls.append((call_id, name, arguments))
        assert handler.reply(tool_packets(call_id, name, arguments)), (
            'could not stream tool call', call_id)

    # -- synthetic provider routing -------------------------------------

    def _child(self, request, handler):
        tools = request.get('tools')
        assert not tools, ('tool-less child request carried tools', tools)
        with self._lock:
            self.child_requests.append(request)
        self.child_started.set()
        # Hold the provider reply open until the test releases it. While held,
        # watch for peer EOF so cancellation can be checked as truly complete.
        while not self.release_child.is_set() and not self.child_closed.is_set():
            try:
                ready, _, _ = select.select([handler.connection], [], [], 0.02)
            except (OSError, ValueError):
                self.child_closed.set()
                break
            if ready:
                try:
                    peek = handler.connection.recv(1, socket.MSG_PEEK)
                except OSError:
                    peek = b''
                if not peek:
                    self.child_closed.set()
                    break
                time.sleep(0.02)
        self.release_child.wait(15)
        try:
            handler.connection.settimeout(1.0)
        except OSError:
            pass
        self.late_write_ok = handler.reply(text_packets(LATE_CHILD_SUCCESS))
        self.late_done.set()

    def _parent_initial(self, request, handler):
        messages = request.get('messages') or []
        last = messages[-1] if messages else {}
        assert last.get('role') == 'user' and last.get('content') == USER_PROMPT, last
        if self.parent_model is None:
            self.parent_model = request.get('model')
        assert self.parent_model == 'fixture', self.parent_model
        names = tool_names(request)
        for required in CONTROLS:
            assert required in names, (required, sorted(names))
        self.parent_requests.append(request)
        self._send_call(handler, 'call_spawn', 'spawn_agent',
                        {'agent_name': 'developer', 'prompt': CHILD_PROMPT, 'wait': 0})

    def _parent_tool(self, request, handler):
        last = request['messages'][-1]
        call_id = last.get('tool_call_id')
        content = last.get('content')
        self.parent_requests.append(request)
        if call_id == 'call_spawn':
            row = decode(content, 'spawn')
            assert isinstance(row, dict), row
            agent_id = row.get('agent_id')
            assert isinstance(agent_id, str) and agent_id.startswith('agent-'), row
            assert row.get('status') == 'running', row
            self.spawn_row = row
            self.agent_id = agent_id
            self.run_id = row.get('run_id')
            # The cancel must target a child whose provider request is open.
            assert self.child_started.wait(6), ('child never reached the provider',
                                                self.child_requests)
            self._send_call(handler, 'call_cancel1', 'cancel_agent',
                            {'agent_id': agent_id})
        elif call_id == 'call_cancel1':
            self.cancel_rows.append(decode(content, 'cancel1'))
            self._send_call(handler, 'call_wait1', 'wait_agent',
                            {'agent_ids': [self.agent_id], 'mode': 'collect', 'max_wait': 5})
        elif call_id == 'call_wait1':
            self.wait_rows.append(decode(content, 'wait1'))
            self.child_closed_before_release = self.child_closed.wait(4)
            self.release_child.set()
            assert self.late_done.wait(6), 'late provider reply was not attempted'
            self._send_call(handler, 'call_cancel2', 'cancel_agent',
                            {'agent_id': self.agent_id})
        elif call_id == 'call_cancel2':
            self.cancel_rows.append(decode(content, 'cancel2'))
            self._send_call(handler, 'call_wait2', 'wait_agent',
                            {'agent_ids': [self.agent_id], 'mode': 'collect', 'max_wait': 5})
        elif call_id == 'call_wait2':
            self.wait_rows.append(decode(content, 'wait2'))
            self._send_call(handler, 'call_list', 'list_agents', {})
        elif call_id == 'call_list':
            self.list_rows = decode(content, 'list')
            assert handler.reply(text_packets(PARENT_SURVIVED)), 'final reply failed'
        else:
            raise AssertionError(('unexpected tool_call_id', call_id, last))


def check_row(row, agent_id, run_id, label):
    assert isinstance(row, dict), (label, row)
    assert row.get('agent_id') == agent_id, (label, row)
    assert row.get('run_id') == run_id, (label, row)
    assert row.get('run_generation') == 1, (label, row)
    assert row.get('read_ok') == 0 and row.get('read_error') == 0, (label, row)
    assert row.get('output') == '', (label, row)
    assert row.get('truncated') is False and row.get('timed_out') is False, (label, row)
    assert 'error' not in row, (label, row)
    assert LATE_CHILD_SUCCESS not in json.dumps(row), (label, row)


def check(fixture):
    errors = '\n'.join(fixture.errors)
    assert not fixture.errors, errors

    assert fixture.agent_id, fixture.spawn_row
    agent_id = fixture.agent_id
    assert isinstance(fixture.run_id, str) and fixture.run_id, fixture.spawn_row

    spawn = fixture.spawn_row
    assert spawn.get('status') == 'running', spawn
    assert spawn.get('agent_name') == 'developer', spawn
    assert spawn.get('job_id') == '', spawn
    check_row(spawn, agent_id, fixture.run_id, 'spawn')

    assert len(fixture.cancel_rows) == 2, fixture.cancel_rows
    assert fixture.cancel_rows[0].get('status') in ('running', 'cancelled'), fixture.cancel_rows
    check_row(fixture.cancel_rows[0], agent_id, fixture.run_id, 'cancel1')
    assert fixture.cancel_rows[1].get('status') == 'cancelled', fixture.cancel_rows
    check_row(fixture.cancel_rows[1], agent_id, fixture.run_id, 'cancel2')

    assert len(fixture.wait_rows) == 2, fixture.wait_rows
    for index, rows in enumerate(fixture.wait_rows):
        assert isinstance(rows, list) and len(rows) == 1, (index, rows)
        assert rows[0].get('status') == 'cancelled', (index, rows)
        check_row(rows[0], agent_id, fixture.run_id, ('wait', index))

    assert isinstance(fixture.list_rows, list) and len(fixture.list_rows) == 1, fixture.list_rows
    assert fixture.list_rows[0].get('status') == 'cancelled', fixture.list_rows
    check_row(fixture.list_rows[0], agent_id, fixture.run_id, 'list')

    # The child request was held open, then closed before any late response
    # was released. Only one child request ever reached the provider.
    assert fixture.child_started.is_set()
    assert fixture.child_closed.is_set(), 'cancel never closed the held child request'
    assert fixture.child_closed_before_release is True, (
        'collection reported cancelled before the child connection closed')
    assert fixture.late_done.is_set()
    assert len(fixture.child_requests) == 1, fixture.child_requests
    child = fixture.child_requests[0]
    assert not child.get('tools'), child.get('tools')
    assert fixture.parent_model == 'fixture' and child.get('model') == fixture.parent_model, (
        child.get('model'), fixture.parent_model)
    contents = [m.get('content') for m in child.get('messages', []) if m.get('role') == 'user']
    assert any(isinstance(text, str) and CHILD_PROMPT in text for text in contents), contents

    assert len(fixture.parent_requests) == 7, len(fixture.parent_requests)
    assert [name for _, name, _ in fixture.calls] == [
        'spawn_agent', 'cancel_agent', 'wait_agent', 'cancel_agent', 'wait_agent', 'list_agents',
    ], fixture.calls
    assert fixture.calls[0][2] == {'agent_name': 'developer', 'prompt': CHILD_PROMPT, 'wait': 0}
    assert fixture.calls[1][2] == {'agent_id': agent_id}
    assert fixture.calls[3][2] == {'agent_id': agent_id}


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    # Keep independent default web search out of this lifecycle-only fixture.
    with CancelChat(binary, args=('--no-search', '--tools', 'spawn_agent')) as session:
        session.send(USER_PROMPT + '\r')
        session.expect('Allow spawn_agent?', timeout=6)
        session.expect('Arguments:', timeout=2)
        session.expect('y/n', timeout=2)
        visible_text = session.text
        for token in ('"agent_name"', '"developer"', '"prompt"', CHILD_PROMPT, '"wait"'):
            assert token in visible_text, (token, visible_text[-1200:])

        # Nothing may launch while the fresh approval prompt waits for input.
        session.read(.15)
        assert len(session.parent_requests) == 1, session.parent_requests
        assert len(session.child_requests) == 0, session.child_requests
        assert not session.child_started.is_set()
        assert session.agent_id is None

        session.send('y')
        try:
            session.expect(PARENT_SURVIVED, timeout=20)
        except AssertionError:
            if session.errors:
                raise AssertionError('\n'.join(session.errors))
            raise
        assert not session.errors, '\n'.join(session.errors)
        check(session)
        session.expect('fixture · tools:5\n', timeout=6)
        assert session.quit() == 0, session.text[-900:]
        check(session)

    print('OK: cancelled child reports truthful terminal state, stays cancelled after late reply, '
          'idempotent cancel, parent survives with no implicit generation')


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1].startswith('-'):
        sys.exit(f'Usage: python3 -B {sys.argv[0]} ./term-llm')
    main()
