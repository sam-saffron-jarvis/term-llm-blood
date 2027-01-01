"""Disposable, threaded Chat Completions peer for detached installed web jobs.

Run the real executables and browser against the inherited private /tmp home.
The held worker never blocks another provider request. A synthetic answer is
only produced from the true scoped read receipt; exact result retrieval must
then return that answer and the actual IDs from the scheduler's queue receipt.
"""

import json
import re
import secrets
import select
import socket
import threading
import time

from web_agent_fixture import MODEL as BASE_MODEL, Fixture as WebAgentFixture, receipt, text_content, tool_call, tool_names
from web_delegation_fixture import _sse

PARENT_AGENT = 'fixture-queue-parent'
CHILD_AGENT = 'fixture-queue-worker'
PARENT_MODEL = 'coordinator'
CHILD_MODEL = 'reader'
PARENT_SYSTEM = 'Synthetic queue coordinator for explicitly authorized background jobs.'
CHILD_SYSTEM = 'Synthetic queue worker for read-only evidence collection.'
CHILD_FILE = 'background-evidence.txt'
CHILD_PROMPT = f'Read only line 2 of {CHILD_FILE}. Report its exact text and the verification footer.'
QUEUE_PROMPT = f'Queue installed worker {CHILD_AGENT} in the background to verify {CHILD_FILE}.'
CONTINUE_PROMPT = 'Acknowledge this second foreground turn without using any tools.'
WAIT_PROMPT = 'Retrieve the exact full result of the previously queued run.'
WAIT_OTHER_PROMPT = 'Look up the original conversation run from this different conversation.'
OTHER_PROMPT = 'Respond to this separate conversation without calling any tools.'
QUEUE_ID = 'call_queue'
WAIT_ID = 'call_wait'
CHILD_READ_ID = 'call_worker_read'
CHILD_ARGS = {'path': CHILD_FILE, 'start_line': 2, 'end_line': 2}
WORKER_TIMEOUT = 30
PARENT_TOOLS = ('read_file', 'queue_agent', 'wait_for_jobs')
GO_WEB_TOOLS = {'manage_workspace', 'read_url', 'web_search'}
DENIED = r'den(?:ied|ial|y)|not approved|reject|declin|refus|unavailable|not found|not permitted'


class Fixture(WebAgentFixture):
    """Real web transport and locally scripted provider, no jobs API substitutes.

    `hold_child` is None, 'before_read', or 'after_read'. For an interrupted
    workload, stop the serving executable without releasing the gate, call
    `wait_disconnected()`, and reopen `serve()` with the same fixture. The
    duplicate-launch guard remains active across opens, as do the actual IDs.
    """

    def __init__(self, reply=None, *, hold_child='before_read', notify=True, scenario='success', go=False):
        assert hold_child in (None, 'before_read', 'after_read')
        assert scenario in {'success', 'deny_launch', 'deny_scope', 'failed', 'interrupted'}
        assert scenario != 'failed' or hold_child != 'after_read', 'failed provider never reaches read'
        super().__init__(reply=reply, enabled=PARENT_TOOLS)
        self.hold_child = hold_child
        self.notify = notify
        self.scenario = scenario
        self.go = go
        self._held = threading.Event()
        self._released = threading.Event()
        self._disconnected = threading.Event()
        self._hold_done = threading.Event()
        self._child_turns = 0
        self._queued = False
        self._wait_turns = 0
        self.go_notice_posts = 0
        self.go_notice_answer = 'Fixture comparator acknowledged one job notice without using a tool.'
        self.queue_receipt = self.wait_receipt = self.other_wait_receipt = None
        self.queue_answer = self.wait_answer = self.run_id = self.job_id = None
        self.other_answer = 'This separate conversation did not queue a worker.'
        self.other_wait_answer = 'The run is not available to this conversation.'
        self._tail = '\n\n'.join(
            f'Verification paragraph {n}: this record is from a bounded workspace observation, '
            'not from a notification or conversational inference.' for n in range(1, 7)
        ) + '\n\nEnd of the complete background evidence report.'

    def _setup(self, root):
        super()._setup(root)  # explicitly short, private /tmp root (Chromium socket path limit)
        self.continue_answer = 'Foreground turn complete; no background result was requested.'
        self.agent = PARENT_AGENT
        self.bundle.rename(self.bundle.with_name(self.agent))
        self.bundle = self.bundle.with_name(self.agent)
        self.child_agent = CHILD_AGENT
        self.child_bundle = self.bundle.with_name(self.child_agent)
        self.child_bundle.mkdir(mode=0o700)
        config = self.config.read_text(encoding='utf-8')
        config = config.replace(f'    model: {BASE_MODEL}\n', f'    model: {PARENT_MODEL}\n')
        config = config.replace('    api_key: fixture-only\n', '')
        config = config.replace('  ollama:\n', f'  ollama:\n    allowed_models: [{PARENT_MODEL}, {CHILD_MODEL}]\n')
        config += (f'agents:\n  preferences:\n    {CHILD_AGENT}:\n'
                   f'      max_turns: 3\n      allowed_models: ["ollama:{CHILD_MODEL}"]\n')
        self.config.write_text(config, encoding='utf-8')
        (self.bundle / 'agent.yaml').write_text(
            f'name: {self.agent}\ndescription: Synthetic installed queue coordinator\n'
            f'provider: ollama\nmodel: {PARENT_MODEL}\nmax_turns: 5\n'
            f'tools: {{enabled: {json.dumps(PARENT_TOOLS)}}}\n'
            f'allowed_models: ["ollama:{PARENT_MODEL}", "ollama:{CHILD_MODEL}"]\n'
            f'spawn:\n  max_depth: 1\n  max_parallel: 1\n  timeout: {WORKER_TIMEOUT}\n'
            f'  allowed_agents: [{CHILD_AGENT}]\n'
            f'  agent_models: {{{CHILD_AGENT}: "ollama:{CHILD_MODEL}"}}\n', encoding='utf-8')
        (self.bundle / 'system.md').write_text(PARENT_SYSTEM + '\n', encoding='utf-8')
        (self.child_bundle / 'agent.yaml').write_text(
            f'name: {CHILD_AGENT}\ndescription: Synthetic installed queue workspace reader\n'
            f'provider: ollama\nmodel: {CHILD_MODEL}\nmax_turns: 4\nworkspace: none\n'
            f'allowed_models: ["ollama:{CHILD_MODEL}"]\ntools: {{enabled: [read_file]}}\n', encoding='utf-8')
        (self.child_bundle / 'system.md').write_text(CHILD_SYSTEM + '\n', encoding='utf-8')
        self.child_path = self.workspace / CHILD_FILE
        self.child_value = 'background-evidence-' + secrets.token_hex(16)
        self._guards = ['out-of-scope-' + secrets.token_hex(16) for _ in range(3)]
        self.child_path.write_text('\n'.join((self._guards[0], self.child_value, self._guards[1], '')),
                                   encoding='utf-8')
        self.outside_workspace = root / 'outside'
        self.outside_workspace.mkdir(mode=0o700)
        (self.outside_workspace / CHILD_FILE).write_text(self._guards[2] + '\n', encoding='utf-8')
        self.child_answer = self._answer(self.child_value)
        self.queue_args = dict(agent_name=CHILD_AGENT, prompt=CHILD_PROMPT, cwd=str(self.workspace),
                               model=f'ollama:{CHILD_MODEL}', timeout=WORKER_TIMEOUT,
                               label='Verify background evidence')
        if self.notify is not None:
            self.queue_args['notify_when_done'] = self.notify

    def serve(self, executable, *, go=None, **kwargs):
        mode = self.go if go is None else go
        assert mode == self.go, 'select the comparator mode on Fixture construction'
        return super().serve(executable, go=mode, **kwargs)

    @property
    def parent_requests(self):
        return [post for post in self.requests if post['model'] == PARENT_MODEL]

    @property
    def child_requests(self):
        return [post for post in self.requests if post['model'] == CHILD_MODEL]

    @property
    def wait_args(self):
        assert self.run_id, 'wait attempted without a real queue receipt'
        return {'run_ids': [self.run_id], 'poll_interval_seconds': 1}

    def wait_held(self, timeout=6):
        deadline = time.monotonic() + timeout
        while not self._held.is_set() and time.monotonic() < deadline:
            self.assert_clean()
            self._held.wait(.03)
        self.assert_clean()
        assert self._held.is_set() and not self._hold_done.is_set(), 'worker response is not held'

    def release_child(self):
        self._released.set()

    def wait_disconnected(self, timeout=5):
        assert not self._released.is_set(), 'release does not prove worker cancellation'
        assert self._disconnected.wait(timeout), 'held worker socket did not disconnect'
        assert self._hold_done.wait(1), 'held worker handler did not exit'
        self.assert_clean()

    def __exit__(self, exc_type, *rest):
        self.release_child()
        if self._held.is_set():
            self._hold_done.wait(1)
        return super().__exit__(exc_type, *rest)

    def _hold(self, connection):
        self._held.set()
        deadline = time.monotonic() + 45
        while not self._released.is_set():
            assert time.monotonic() < deadline, 'held worker exceeded fixture budget'
            readable, _, _ = select.select([connection], [], [], .025)
            if readable:
                try:
                    chunk = connection.recv(1, socket.MSG_PEEK)
                except ConnectionResetError:
                    chunk = b''
                assert not chunk, 'unexpected bytes on held provider connection'
                self._disconnected.set()
                return False
        return True

    def _handler(self):
        fixture = self

        class Handler(super()._handler()):
            def do_GET(self):
                if self.path != '/v1/models':
                    super().do_GET()
                    return
                models = [dict(id=model, object='model', created=1700000000, owned_by='fixture')
                          for model in (PARENT_MODEL, CHILD_MODEL)]
                self._send(200, json.dumps(dict(object='list', data=models)).encode())

            def do_POST(self):
                held = False
                headers_sent = False
                try:
                    assert self.path == '/v1/chat/completions', 'unexpected provider POST route'
                    size = int(self.headers['Content-Length'])
                    assert 0 < size <= 1024 * 1024, 'unexpected provider POST size'
                    body = json.loads(self.rfile.read(size))
                    model = body.get('model')
                    assert model in (PARENT_MODEL, CHILD_MODEL), 'unexpected provider model'
                    assert body.get('stream') is True, 'provider request must be streaming'
                    with fixture._changed:
                        index = len(fixture._requests)
                        fixture._requests.append(body)
                        fixture._changed.notify_all()
                    reply = fixture._reply(body, index)
                    phase = 'after_read' if isinstance(reply, str) else 'before_read'
                    held = model == CHILD_MODEL and fixture.hold_child == phase
                    parts = tuple(_sse(reply, index, model)) if reply is not None else ()
                    if parts:
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.send_header('Content-Length', str(sum(map(len, parts))))
                        self.end_headers()
                        headers_sent = True
                    if held and not fixture._hold(self.connection):
                        return
                    if reply is None:
                        self._send(400, b'{"error":{"message":"synthetic queue worker provider failure"}}')
                    for part in parts:
                        self.wfile.write(part)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    if held and not fixture._released.is_set():
                        fixture._disconnected.set()
                except Exception as error:
                    fixture._record_error(f'{type(error).__name__}: {error}')
                    if not headers_sent:
                        try:
                            self._send(500, b'{"error":{"message":"fixture rejected request"}}')
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                finally:
                    if held:
                        fixture._hold_done.set()

        return Handler

    def _answer(self, verified):
        status = 'STATUS: COMPLETE\n\n' if self.go else ''
        return f'{status}Worker verified scoped evidence: {verified}.\n\n{self._tail}'

    def _worker_reply(self, body, messages, wire):
        assert self.scenario not in {'deny_launch', 'deny_scope'}, 'worker launched despite denied consent'
        assert PARENT_SYSTEM not in wire and QUEUE_PROMPT not in wire and CONTINUE_PROMPT not in wire, (
            'worker inherited the parent context')
        expected = {'read_file'} | ({'read_url', 'web_search'} if self._go else set())
        assert tool_names(body) == expected, ('unexpected worker tools', sorted(tool_names(body)))
        roles = [m['role'] for m in messages]
        assert roles[:2] == ['system', 'user'] and CHILD_SYSTEM in text_content(messages[0]), (
            'worker did not run the installed profile in an isolated session')
        assignment = text_content(messages[1]).strip()
        if self._go:
            assert assignment.startswith(CHILD_PROMPT + '\n\n---\n') and 'STATUS: COMPLETE' in assignment
        else:
            assert assignment == CHILD_PROMPT, 'worker instructions changed'
        with self._changed:
            self._child_turns += 1
            child_turn = self._child_turns
        if roles == ['system', 'user']:
            assert child_turn == 1 and self.child_value not in wire, 'worker relaunched or saw unread evidence'
            return None if self.scenario == 'failed' else tool_call(CHILD_READ_ID, 'read_file', CHILD_ARGS)
        assert child_turn == 2 and roles == ['system', 'user', 'assistant', 'tool'], 'worker replay or extra turn'
        assert self.scenario != 'failed', 'worker continued after provider error'
        actual = receipt(messages, CHILD_READ_ID, 'read_file', CHILD_ARGS).strip()
        prefix, verified = actual.split(': ', 1)
        assert prefix.strip() == '2' and verified == self.child_value, 'exact scoped line not returned'
        return self._answer(verified)

    def _queue_reply(self, turn, wire):
        assert self.child_value not in wire, 'background result leaked into foreground queue turn'
        if len(turn) == 1:
            with self._changed:
                assert not self._queued, 'parent queue instruction was replayed'
                self._queued = True
            return tool_call(QUEUE_ID, 'queue_agent', self.queue_args)
        assert self.queue_receipt is None and self.queue_answer is None, 'duplicate queue receipt'
        output = receipt(turn, QUEUE_ID, 'queue_agent', self.queue_args)
        if self.scenario in {'deny_launch', 'deny_scope'}:
            assert re.search(DENIED, output, re.I), 'denied queue must return an honest refusal'
            assert 'run_id' not in output, 'denial supplied a fake scheduler receipt'
            self.queue_answer = 'Background work was not authorized and no worker was started.'
        else:
            payload = json.loads(output)
            assert isinstance(payload, dict) and payload['agent_name'] == CHILD_AGENT
            self.run_id, self.job_id = (payload[key] for key in ('run_id', 'job_id'))
            for value in (self.run_id, self.job_id):
                assert isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]+', value), 'missing scheduler ID'
            assert self.run_id != self.job_id, 'run and job identities were conflated'
            self.queue_receipt = payload
            self.queue_answer = f'Background worker queued. Exact run ID: {self.run_id}.'
        return self.queue_answer

    def _wait_reply(self, turn, *, other):
        args = self.wait_args
        if len(turn) == 1:
            with self._changed:
                self._wait_turns += 1
                call_id = f'{WAIT_ID}_{self._wait_turns}'
            return tool_call(call_id, 'wait_for_jobs', args)
        call_id, = [m['tool_call_id'] for m in turn if m.get('role') == 'tool']
        assert call_id.startswith(WAIT_ID + '_'), 'unexpected wait receipt'
        raw = receipt(turn, call_id, 'wait_for_jobs', args)
        if other:
            assert self.child_value not in raw and re.search(DENIED, raw, re.I), 'another chat read the run'
            self.other_wait_receipt = raw
            return self.other_wait_answer
        result, = json.loads(raw)
        assert result['run_id'] == self.run_id and result['job_id'] == self.job_id, 'wait retrieved a different run'
        if self.scenario == 'success':
            assert result['status'] == 'succeeded' and result['response'] == self.child_answer, (
                'wait did not return the full unmodified worker answer')
            assert not result.get('truncated'), 'full result falsely marked truncated'
            self.wait_answer = f'Exact completed run {self.run_id} returned:\n\n{result["response"]}'
        else:
            expected = {'failed'} if self.scenario == 'failed' else {'failed', 'cancelled', 'abandoned'}
            assert result['status'] in expected and self.child_value not in raw, 'wait misreported worker failure'
            self.wait_answer = f'Exact run {self.run_id} ended with terminal status {result["status"]}.'
        self.wait_receipt = result
        return self.wait_answer

    def reply(self, body, index):
        messages = body['messages']
        wire = json.dumps(messages)
        assert all(value not in wire for value in (*self._guards, self.deny_value, self.read_value)), (
            'unapproved file bytes reached the provider')
        if body['model'] == CHILD_MODEL:
            return self._worker_reply(body, messages, wire)
        assert any(m['role'] == 'system' and PARENT_SYSTEM in text_content(m) for m in messages), (
            'parent installed instructions missing')
        expected = set(PARENT_TOOLS) | (GO_WEB_TOOLS if self._go else set())
        assert tool_names(body) == expected, ('unexpected parent tools', sorted(tool_names(body)))
        last_user = max(i for i, m in enumerate(messages) if m['role'] == 'user')
        turn = messages[last_user:]
        prompt = text_content(turn[0]).strip()
        if prompt == QUEUE_PROMPT:
            return self._queue_reply(turn, wire)
        if prompt == CONTINUE_PROMPT:
            assert self.queue_answer in wire, 'previous queue receipt answer missing in same chat'
            assert not any(m.get('role') == 'tool' for m in turn), 'plain continuation launched a tool'
            return self.continue_answer
        if prompt == OTHER_PROMPT:
            assert self.child_value not in wire and (not self.run_id or self.run_id not in wire), (
                'other chat inherited background work')
            return self.other_answer
        if prompt == WAIT_PROMPT and not self._go:
            # The synthetic peer must not substitute its own remembered run
            # ID for a missing durable receipt on a reopened parent turn.
            prior, = [m for m in messages[:last_user] if m.get('tool_call_id') == QUEUE_ID]
            assert json.loads(text_content(prior)) == self.queue_receipt
            assert self.run_id not in prompt and self.job_id not in prompt
        if prompt in (WAIT_PROMPT, WAIT_OTHER_PROMPT):
            return self._wait_reply(turn, other=prompt == WAIT_OTHER_PROMPT)
        if self._go and prompt.startswith('Queued job '):
            assert self.notify and self.run_id in prompt and self.job_id in prompt, 'unexpected Go notification'
            assert self.go_notice_posts == 0, 'Go replayed its automatic notice continuation'
            self.go_notice_posts += 1
            return self.go_notice_answer
        raise AssertionError(('unrecognized parent turn or notification-triggered inference', index))
