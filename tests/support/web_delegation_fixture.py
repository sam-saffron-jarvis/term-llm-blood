"""Installed browser-agent pair and real loopback Chat Completions oracle.

The web agent harness owns the short private /tmp root, environment, and executable.
This fixture never provides the worker's nonce until its actual scoped read
receipt appears in the worker request, nor answers the parent with that nonce
until the matched spawn receipt contains the worker's actual final message.
"""

import json
import re
import secrets
import select
import socket
import threading
import time

from web_agent_fixture import (
    MODEL as WEB_AGENT_MODEL, READ_FILE, READ_ID, Fixture as WebAgentFixture, last_user, receipt, text_content,
    tool_call, tool_names,
)

PARENT_AGENT = 'fixture-delegation-parent'
CHILD_AGENT = 'fixture-delegation-child'
MISSING_AGENT = 'fixture-delegation-missing'
PARENT_MODEL = 'coordinator'
CHILD_MODEL = 'evidence-reader'
PARENT_SYSTEM = 'Synthetic delegation coordinator: inspect the repository and delegate evidence collection.'
CHILD_SYSTEM = 'Synthetic delegation evidence reader: independently verify a scoped repository fact.'
CHILD_FILE = 'delegated-evidence.txt'
ATTACHMENT_FILE = 'browser-sample.txt'
SPAWN_PROMPT = 'Inspect this repository and delegate the second evidence read to the installed reader.'
CONTINUE_PROMPT = 'Continue this session and repeat the verified child evidence without using a tool.'
CHILD_PROMPT = f'Read only line 2 of {CHILD_FILE} and report the evidence.'
SPAWN_ID = 'call_spawn'
CHILD_READ_ID = 'call_child_read'
CHILD_ARGS = {'path': CHILD_FILE, 'start_line': 2, 'end_line': 2}
READ_ARGS = {'path': READ_FILE}
SPAWN_ARGS = {'agent_name': CHILD_AGENT, 'prompt': CHILD_PROMPT}

_FAILURES = {
    'deny_spawn': ('The delegation was denied.', r'den(?:ied|ial|y)|reject|declin|refus|not approved'),
    'deny_read': ('The child read was denied; no evidence was verified.',
                  r'den(?:ied|ial|y)|reject|declin|refus|not approved'),
    'provider_error': ('The child provider failed; no evidence was verified.',
                        r'provider|503|upstream|HTTP|synthetic'),
    'unavailable': ('The named worker was unavailable; no evidence was verified.',
                    r'unavailable|not found|unknown|missing|resolv|install'),
    'timeout': ('The child timed out; no evidence was verified.', r'timed?\s*out|timeout|deadline'),
    'prior': ('Delegation is not supported by this executable.', r'unknown|unsupported|not enabled|unavailable'),
}


def _sse(reply, index, model):
    def event(delta, finish=None):
        frame = dict(id=f'chatcmpl-{index}', object='chat.completion.chunk',
                     created=1700000000, model=model,
                     choices=[dict(index=0, delta=delta, finish_reason=finish)])
        return ('data: ' + json.dumps(frame) + '\n\n').encode()

    if isinstance(reply, str):
        mid = max(1, len(reply) // 2)
        yield event(dict(role='assistant', content=reply[:mid]))
        yield event(dict(content=reply[mid:]))
        yield event({}, 'stop')
    else:
        call_id, name, args = reply
        args = json.dumps(args, separators=(',', ':'))
        mid = max(1, len(args) // 2)
        yield event(dict(role='assistant', tool_calls=[dict(index=0, id=call_id,
                    type='function', function=dict(name=name, arguments=args[:mid]))]))
        yield event(dict(tool_calls=[dict(index=0, function=dict(arguments=args[mid:]))]))
        yield event({}, 'tool_calls')
    yield b'data: [DONE]\n\n'


class Fixture(WebAgentFixture):
    """Successful parent read/spawn and worker read by default.

    `hold_child` blocks the first worker response before any tool is emitted.
    Cancellation/timeout tests can verify the upstream closed without releasing
    it. `attachment` requires a real text upload on the first parent turn.
    `prior` installs a compatible parent without spawn configured.
    """

    def __init__(self, reply=None, *, hold_child=False, attachment=False, scenario='success',
                 timeout=None, parent_read=True, prior=False):
        assert scenario in {'success', 'cancel'} | (_FAILURES.keys() - {'prior'}), 'unknown fixture scenario'
        assert not prior or scenario == 'success', 'prior fixture is a separate control'
        self.scenario = 'prior' if prior else scenario
        self.attachment = attachment
        self.parent_read = parent_read
        self.timeout = timeout if timeout is not None else (1 if scenario == 'timeout' else 45)
        assert 1 <= self.timeout <= 60, 'fixture timeout must be bounded'
        self.hold_child = hold_child or scenario in {'cancel', 'timeout'}
        self._child_connected = threading.Event()
        self._child_release = threading.Event()
        self._child_disconnected = threading.Event()
        self._child_done = threading.Event()
        super().__init__(reply=reply, enabled=('read_file',) if prior else ('read_file', 'spawn_agent'))

    def _setup(self, root):
        super()._setup(root)
        self.agent = PARENT_AGENT
        old_bundle = self.bundle
        self.bundle = old_bundle.with_name(self.agent)
        old_bundle.rename(self.bundle)
        self.child_agent = CHILD_AGENT
        self.spawn_args = dict(SPAWN_ARGS)
        if self.scenario == 'unavailable':
            self.spawn_args['agent_name'] = MISSING_AGENT
        self.child_path = self.workspace / CHILD_FILE
        self.child_value = 'child-evidence-' + secrets.token_hex(16)
        self._guards = tuple('out-of-range-' + secrets.token_hex(16) for _ in range(2))
        self.child_path.write_text('\n'.join((self._guards[0], self.child_value, self._guards[1], '')),
                                   encoding='utf-8')
        attachments = root / 'attachments'
        attachments.mkdir(mode=0o700)
        self.attachment_path = attachments / ATTACHMENT_FILE
        self.attachment_value = 'attachment-' + secrets.token_hex(16)
        self.attachment_bytes = (f'Synthetic upload: {self.attachment_value}\n'
                                 '  Evidence is not inherited — café.\n').encode('utf-8')
        self.attachment_path.write_bytes(self.attachment_bytes)
        self.child_answer = f'Child verified scoped evidence: {self.child_value}.'
        self.spawn_answer = (f'Parent received verified child evidence: {self.child_value}.'
                             if self.scenario == 'success' else _FAILURES.get(self.scenario, ('', ''))[0])
        self.continue_answer = f'Earlier verified child evidence: {self.child_value}.'
        config = self.config.read_text(encoding='utf-8')
        config = config.replace(f'    model: {WEB_AGENT_MODEL}\n', f'    model: {PARENT_MODEL}\n')
        if self.scenario != 'prior':
            config = config.replace('  ollama:\n', f'  ollama:\n    allowed_models: [{PARENT_MODEL}, {CHILD_MODEL}]\n')
            config += (f'agents:\n  preferences:\n    {CHILD_AGENT}:\n'
                       f'      max_turns: 3\n      allowed_models: ["ollama:{CHILD_MODEL}"]\n')
        self.config.write_text(config, encoding='utf-8')
        parent_yaml = (f'name: {self.agent}\ndescription: Synthetic installed delegation coordinator\n'
                       f'provider: ollama\nmodel: {PARENT_MODEL}\nmax_turns: 5\n'
                       f'tools: {{enabled: {json.dumps(self._enabled)}}}\n')
        if self.scenario != 'prior':
            names = [CHILD_AGENT]
            if self.scenario == 'unavailable':
                names.append(MISSING_AGENT)
            parent_yaml += (f'allowed_models: ["ollama:{PARENT_MODEL}", "ollama:{CHILD_MODEL}"]\n'
                            f'spawn:\n  max_depth: 1\n  max_parallel: 1\n  timeout: {self.timeout}\n'
                            f'  allowed_agents: {json.dumps(names)}\n'
                            f'  agent_models: {{{CHILD_AGENT}: "ollama:{CHILD_MODEL}"}}\n')
        (self.bundle / 'agent.yaml').write_text(parent_yaml, encoding='utf-8')
        (self.bundle / 'system.md').write_text(PARENT_SYSTEM + '\n', encoding='utf-8')
        self.child_bundle = self.bundle.with_name(CHILD_AGENT)
        self.child_bundle.mkdir(mode=0o700)
        (self.child_bundle / 'agent.yaml').write_text(
            f'name: {CHILD_AGENT}\ndescription: Synthetic installed delegation evidence reader\n'
            f'provider: ollama\nmodel: {CHILD_MODEL}\nmax_turns: 4\n'
            f'allowed_models: ["ollama:{CHILD_MODEL}"]\ntools: {{enabled: [read_file]}}\n', encoding='utf-8')
        (self.child_bundle / 'system.md').write_text(CHILD_SYSTEM + '\n', encoding='utf-8')

    def __exit__(self, exc_type, *rest):
        self.release_child()
        if self._child_connected.is_set():
            self._child_done.wait(timeout=1)
        return super().__exit__(exc_type, *rest)

    def wait_requests(self, count, timeout=5):
        return self.wait_posts(count, timeout)

    def release_child(self):
        """Permit the first held worker response to emit its tool call."""
        self._child_release.set()

    def assert_child_connected(self, timeout=5):
        assert self._child_connected.wait(timeout), 'worker did not open a held upstream response'
        self.assert_clean()
        assert not self._child_done.is_set(), 'worker response ended instead of remaining held'

    def assert_child_disconnected(self, timeout=5):
        assert not self._child_release.is_set(), 'test released worker before checking cancellation'
        assert self._child_disconnected.wait(timeout), 'worker upstream kept running after stop/deadline'
        self.assert_clean()

    def _hold(self, connection):
        self._child_connected.set()
        deadline = time.monotonic() + 55
        while not self._child_release.is_set():
            if time.monotonic() >= deadline:
                raise AssertionError('held worker exceeded fixture budget')
            readable, _, _ = select.select([connection], [], [], .025)
            if readable:
                try:
                    chunk = connection.recv(1, socket.MSG_PEEK)
                except ConnectionResetError:
                    chunk = b''
                assert not chunk, 'unexpected bytes on held worker connection'
                self._child_disconnected.set()
                return False
        return True

    def _handler(self):
        fixture = self

        class Handler(super()._handler()):
            def do_GET(self):
                if self.path != '/v1/models':
                    super().do_GET()
                    return
                data = [dict(id=model, object='model', created=1700000000, owned_by='fixture')
                        for model in (PARENT_MODEL, CHILD_MODEL)]
                self._send(200, json.dumps(dict(object='list', data=data)).encode())

            def do_POST(self):
                held = False
                headers_sent = False
                try:
                    assert self.path == '/v1/chat/completions', 'unexpected provider POST route'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024, 'unexpected provider POST size'
                    body = json.loads(self.rfile.read(size))
                    with fixture._changed:
                        index = len(fixture._requests)
                        fixture._requests.append(body)
                        fixture._changed.notify_all()
                    model = body.get('model')
                    assert model in {PARENT_MODEL, CHILD_MODEL}, 'unexpected provider model'
                    assert body.get('stream') is True, 'provider request must be streaming'
                    reply = fixture._reply(body, index)
                    if reply is None:
                        self._send(503, b'{"error":{"message":"synthetic child provider unavailable"}}')
                        return
                    parts = tuple(_sse(reply, index, model))
                    held = (fixture.hold_child and model == CHILD_MODEL
                            and not fixture._child_connected.is_set())
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(sum(map(len, parts))))
                    self.end_headers()
                    headers_sent = True
                    if held and not fixture._hold(self.connection):
                        return
                    for part in parts:
                        self.wfile.write(part)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    if held and not fixture._child_release.is_set():
                        fixture._child_disconnected.set()
                except Exception as error:
                    fixture._record_error(f'{type(error).__name__}: {error}')
                    if not headers_sent:
                        try:
                            self._send(500, b'{"error":{"message":"fixture rejected request"}}')
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                finally:
                    if held:
                        fixture._child_done.set()

        return Handler

    def _assert_attachment(self, messages):
        users = '\n'.join(text_content(m) for m in messages if m['role'] == 'user')
        if not self.attachment:
            assert self.attachment_value not in users, 'unselected attachment reached parent'
            return
        assert users.count(self.attachment_value) == 1, 'parent lost or duplicated the uploaded text'
        pattern = rf'--- BEGIN USER-PROVIDED FILE: {re.escape(ATTACHMENT_FILE)} \(text/plain\) ---\n```(?:text)?\n(.*?)\n```\n'
        match = re.search(pattern, users, re.S)
        assert match and match[1].encode('utf-8') == self.attachment_bytes, 'uploaded text changed'

    def _worker_reply(self, body, index):
        messages = body['messages']
        assert self.scenario in {'success', 'deny_read', 'cancel', 'timeout', 'provider_error'}, (
            'worker launched despite rejection')
        assert len(messages) in {2, 4}, 'worker inherited a previous turn'
        assert [m['role'] for m in messages[:2]] == ['system', 'user'], 'worker context not isolated'
        assert CHILD_SYSTEM in text_content(messages[0]), 'installed child instructions missing'
        assert text_content(messages[1]).strip() == CHILD_PROMPT, 'worker did not receive exact assignment'
        wire = json.dumps(messages)
        assert not any(value in wire for value in (PARENT_SYSTEM, self.attachment_value, ATTACHMENT_FILE,
                                                    self.read_value, SPAWN_PROMPT)), 'worker inherited parent data'
        expected = {'read_file'}
        if self._go:
            # Pinned Go additionally exposes these tools; this peer never invokes them.
            expected |= {'manage_workspace', 'read_url', 'web_search'}
        assert tool_names(body) == expected, ('worker tool inventory changed', sorted(tool_names(body)))
        first = 2 if self.parent_read else 1
        if len(messages) == 2:
            assert index == first, 'worker launched twice or before the parent tool call'
            assert self.child_value not in wire, 'unread child evidence arrived before approval'
            if self.scenario == 'provider_error':
                return None
            return tool_call(CHILD_READ_ID, 'read_file', CHILD_ARGS)
        assert index == first + 1, 'unexpected worker follow-up'
        value = receipt(messages, CHILD_READ_ID, 'read_file', CHILD_ARGS)
        if self.scenario == 'deny_read':
            assert self.child_value not in wire and re.search(_FAILURES['deny_read'][1], value, re.I), (
                'worker did not receive truthful read denial')
            return 'Child read was denied and evidence could not be verified.'
        assert self.scenario == 'success', 'worker continued after failure/stop'
        assert value.strip() == f'2: {self.child_value}', 'worker did not receive exact approved line'
        return self.child_answer

    def _assert_spawn_receipt(self, messages, *, historical=False):
        args = self.spawn_args
        if historical and not self._go:
            args = {'agent_name': CHILD_AGENT, 'model': CHILD_MODEL,
                    'label': self.spawn_args.get('label', 'Delegated task')}
            assert self.spawn_args['prompt'] not in json.dumps(messages), 'continuation leaked the private worker task'
        output = receipt(messages, SPAWN_ID, 'spawn_agent', args)
        try:
            payload = json.loads(output)
        except json.JSONDecodeError:
            payload = {}
        if self.scenario == 'success':
            assert isinstance(payload, dict) and payload.get('status') == 'completed', 'missing completed spawn status'
            assert payload.get('agent_name') == CHILD_AGENT, 'spawn receipt for wrong installed worker'
            assert payload.get('output', '').strip() == self.child_answer, 'parent did not receive actual child result'
        else:
            read_refusal = (self.scenario == 'deny_read' and payload.get('output', '').strip() ==
                            'Child read was denied and evidence could not be verified.')
            assert payload.get('status') != 'completed' or read_refusal, 'failure reported as successful spawn'
            assert re.search(_FAILURES[self.scenario][1], output, re.I), 'missing truthful failure receipt'

    def reply(self, body, index):
        messages = body['messages']
        wire = json.dumps(messages)
        assert self.deny_value not in wire and not any(guard in wire for guard in self._guards), (
            'out-of-scope repository bytes reached provider')
        if body['model'] == CHILD_MODEL:
            return self._worker_reply(body, index)
        assert any(m['role'] == 'system' and PARENT_SYSTEM in text_content(m) for m in messages), (
            'installed parent instructions missing')
        expected = set(self._enabled)
        if self._go:
            expected |= {'manage_workspace', 'read_url', 'web_search'}
            if 'spawn_agent' in expected:
                expected |= {'cancel_agent', 'continue_agent', 'list_agents', 'wait_agent'}
        assert tool_names(body) == expected, ('parent tool inventory changed', sorted(tool_names(body)))
        self._assert_attachment(messages)
        prompt = last_user(body)
        first_spawn = 1 if self.parent_read else 0
        if self.parent_read and index == 0:
            assert SPAWN_PROMPT in prompt, 'missing first parent assignment'
            assert self.read_value not in wire and self.child_value not in wire, 'unread evidence reached parent'
            return tool_call(READ_ID, 'read_file', READ_ARGS)
        if self.parent_read:
            assert self.read_value in receipt(messages, READ_ID, 'read_file', READ_ARGS), 'missing actual parent read'
        if index == first_spawn:
            assert SPAWN_PROMPT in prompt and self.child_value not in wire, 'spawn was not fresh and scoped'
            return tool_call(SPAWN_ID, 'spawn_agent', self.spawn_args)
        assert self.scenario != 'cancel', 'parent continued after cancellation'
        self._assert_spawn_receipt(messages, historical=prompt == CONTINUE_PROMPT)
        if self.scenario != 'success':
            assert self.child_value not in wire, 'unapproved child evidence reached parent'
        if prompt == CONTINUE_PROMPT:
            assert self.scenario == 'success' and index == first_spawn + 4, 'unexpected continuation'
            assert any(m['role'] == 'assistant' and self.spawn_answer in text_content(m) for m in messages), (
                'previous assistant final missing on continuation')
            return self.continue_answer
        assert SPAWN_PROMPT in prompt, 'unexpected parent prompt'
        workers = {'success': {2}, 'deny_spawn': {0}, 'deny_read': {1, 2}, 'prior': {0},
                   'provider_error': {1}, 'timeout': {1}, 'unavailable': {0}}
        assert index - first_spawn - 1 in workers[self.scenario], 'unexpected worker launch/replay count'
        return self.spawn_answer
