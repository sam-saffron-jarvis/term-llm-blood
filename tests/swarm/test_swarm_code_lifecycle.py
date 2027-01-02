#!/usr/bin/env python3
"""Exercise native swarm scheduling with real concurrent, isolated fake inference."""

from collections import Counter
import http.server
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from ask_driver import encode, tool


PARENT = 'Parent: run the synthetic roster.'
WORKER = re.compile(r'^fake worker (\d+)$')
BIG_TEXT = '<' * 600  # Under 2000 bytes before JSON's HTML escapes, over afterward.


def call(name, args, call_id='cell'):
    return tool(call_id, name, json.dumps(args))


def script(code, **options):
    return call('spawn_script', dict(code=code, max_wait=30, max_output_tokens=4000) | options)


def user_message(request):
    content = next(m['content'] for m in request['messages'] if m['role'] == 'user')
    return content.rsplit('\n', 1)[-1] if isinstance(content, str) else content


def tool_content(request, call_id='cell'):
    return next(m['content'] for m in request['messages']
                if m.get('role') == 'tool' and m.get('tool_call_id') == call_id)


def cell_payload(request):
    output, receipt = tool_content(request).strip().rsplit('\n', 1)
    assert json.loads(receipt)['status'] == 'completed', receipt
    return json.loads(output)


def roster(count, concurrency, *, override=True):
    agents = [dict(agent='developer', prompt=f'fake worker {i:02}') for i in range(1, count + 1)]
    if override:
        agents[0]['model'] = 'ollama:alternate'
    return dict(agents=agents, concurrency=concurrency, max_turns=1)


class Provider:
    def __init__(self, reply):
        self.reply = reply
        self.requests = []
        self.errors = []
        self.condition = threading.Condition()
        self.active = self.peak = 0

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='swarm-code-fixture-')
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        (self.work / 'marker.txt').write_text('synthetic tool input\n')
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                user = user_message(request)
                child = WORKER.fullmatch(user) is not None if isinstance(user, str) else False
                with fixture.condition:
                    fixture.requests.append(request)
                    if child:
                        fixture.active += 1
                        fixture.peak = max(fixture.active, fixture.peak)
                    fixture.condition.notify_all()
                try:
                    reply = fixture.reply(request, user)
                    if isinstance(reply, int):
                        self.send_error(reply, 'synthetic provider failure')
                        return
                    packets = b''.join(encode(packet) for packet in reply)
                    finish = 'tool_calls' if b'"tool_calls"' in packets else 'stop'
                    packets += encode({'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]})
                    packets += b'data: [DONE]\n\n'
                except Exception as exc:
                    fixture.errors.append(exc)
                    self.send_error(400)
                    return
                finally:
                    if child:
                        with fixture.condition:
                            fixture.active -= 1
                            fixture.condition.notify_all()
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(len(packets)))
                    self.end_headers()
                    self.wfile.write(packets)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.request_queue_size = 128
        self.server.socket.listen(128)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        self.thread.start()
        cfg = self.root / '.config/term-llm'
        cfg.mkdir(parents=True)
        (cfg / 'config.yaml').write_text('default_provider: ollama\nproviders:\n  ollama:\n'
                                         '    type: openai_compatible\n    model: fixture\n'
                                         f'    base_url: http://127.0.0.1:{self.server.server_port}/v1\n')
        self.env = dict(HOME=str(self.root), XDG_CONFIG_HOME=str(cfg.parent),
                        XDG_DATA_HOME=str(self.root / 'data'), XDG_STATE_HOME=str(self.root / 'state'),
                        XDG_CACHE_HOME=str(self.root / 'cache'), TMPDIR=str(self.root),
                        PATH='/usr/bin:/bin', TERM='xterm-256color', SHELL='/bin/sh',
                        TERM_LLM_SKIP_UPDATE_CHECK='1')
        self.proc = subprocess.Popen([BINARY, 'ask', '@developer', '--yolo', PARENT], cwd=self.work,
                                     env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, start_new_session=True)
        return self

    def __exit__(self, *_):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.communicate(timeout=5)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.tmp.cleanup()

    def wait_for_peak(self, peak, timeout=14):
        with self.condition:
            return self.condition.wait_for(lambda: self.peak >= peak, timeout=timeout)

    def finish(self):
        out, err = self.proc.communicate(timeout=25)
        assert not self.errors, self.errors
        assert self.proc.returncode == 0 and b'Parent finished.' in out, (out, err)


class SwarmCodeLifecycle(unittest.TestCase):
    def run_queue(self, count, limit, peak, *, mixed=False):
        options = roster(count, limit)
        release = threading.Event()
        result = {}
        collected = []

        def reply(request, user):
            if user == PARENT:
                if not any(m['role'] == 'tool' for m in request['messages']):
                    return [script(f'return await swarm.run({json.dumps(options)});')]
                result.update(cell_payload(request))
                if mixed:
                    if any(m.get('tool_call_id') == 'collect' for m in request['messages']):
                        collected.extend(json.loads(tool_content(request, 'collect')))
                    else:
                        ids = [result['members'][i]['agent_id'] for i in (0, 3)]
                        return [call('wait_agent', {'agent_ids': ids, 'max_wait': 0}, 'collect')]
                return ['Parent finished.']
            match = WORKER.fullmatch(user)
            assert match, user
            i = int(match[1])
            assert release.wait(18), 'scheduler failed to fill active slots'
            if i == 1:
                time.sleep(.15)  # The first member must finish behind other members.
            if mixed and i == 2:
                return [call('read_file', {'path': 'marker.txt'}, 'read')]
            if mixed and i == 3:
                return 400
            return [BIG_TEXT if mixed and i == 4 else f'answer {i}']

        with Provider(reply) as fixture:
            try:
                reached = fixture.wait_for_peak(peak)
                # Keep the first batch blocked briefly so an implementation
                # exceeding the limit cannot hide its extra in-flight calls.
                time.sleep(.25)
            finally:
                release.set()
            fixture.finish()
            self.assertTrue(reached)
            self.assertEqual(fixture.peak, peak)
            requests = [r for r in fixture.requests if user_message(r) != PARENT]
            self.assertEqual(Counter(user_message(r) for r in requests),
                             Counter(f'fake worker {i:02}' for i in range(1, count + 1)))
            overrides = {user_message(r): r['model'] for r in requests}
            self.assertEqual(overrides.pop('fake worker 01'), 'alternate')
            self.assertEqual(set(overrides.values()), {'fixture'})
            for request in requests:
                self.assertNotIn('spawn_agent', [t['function']['name'] for t in request.get('tools', [])])

        self.assertEqual(result['status'], 'partial' if mixed else 'completed')
        self.assertEqual(result['counts'], ({'total': count, 'completed': count - 2, 'turn_limit': 1,
                                            'failed': 1} if mixed else {'total': count, 'completed': count}))
        self.assertEqual([m['id'] for m in result['members']], [f'w{i:02}' for i in range(1, count + 1)])
        self.assertEqual(len(set(m['agent_id'] for m in result['members'])), count)
        self.assertEqual(result['board_posts'], 0)
        if mixed:
            by_id = {m['agent_id']: m for m in collected}
            self.assertEqual(by_id[result['members'][0]['agent_id']]['output'], 'answer 1')
            self.assertEqual(by_id[result['members'][3]['agent_id']]['output'], BIG_TEXT)
        for i, member in enumerate(result['members'], 1):
            self.assertEqual(member['agent'], 'developer')
            self.assertEqual(member['provider'], 'ollama')
            self.assertEqual(member['model'], 'alternate' if i == 1 else 'fixture')
            if mixed and i in (2, 3, 4):
                self.assertEqual(member['status'], {2: 'turn_limit', 3: 'failed', 4: 'completed'}[i])
                if i == 4:
                    self.assertTrue(member['result_pending'])
                    self.assertNotIn('output', member)
            else:
                self.assertEqual(member['output'], f'answer {i}')
                self.assertNotIn('result_pending', member)

    def test_twenty_members_with_queue_turn_limit_and_partial_receipt(self):
        self.run_queue(20, 4, 4, mixed=True)

    def test_developer_host_caps_active_members_at_fifty(self):
        self.run_queue(52, 0, 50)

    def test_parent_board_lists_reads_and_steers_without_replaying_launch(self):
        result = {}
        code = """
const running = swarm.run({label:'Parent steering', concurrency:1, max_turns:3,
  agents:[{name:'first',agent:'developer',prompt:'fake worker 01'},
          {name:'second',agent:'developer',prompt:'fake worker 02'}]});
const [live] = await swarm.list();
let error;
try { await swarm.post(live.id, {to:['second','missing'], message:'must not arrive'}); }
catch (e) { error = [e.code, e.message]; }
const delivery = await swarm.post(live.id, {to:['second','second'], message:'synthetic steering'});
const run = await running;
const page = await swarm.read(run.id, {after:0});
return {delivery, error, run, page, live};
"""

        def reply(request, user):
            if user == PARENT:
                if not any(m['role'] == 'tool' for m in request['messages']):
                    return [script(code)]
                result.update(cell_payload(request))
                return ['Parent finished.']
            text = json.dumps(request['messages'])
            assert 'must not arrive' not in text, request
            if user == 'fake worker 01':
                if not any(m['role'] == 'tool' for m in request['messages']):
                    return [call('board_read', {'after': 1, 'wait_ms': 3000}, 'wait-for-parent')]
                return ['First worker finished.']
            assert user == 'fake worker 02', request
            assert '[Swarm parent: message from the agent that launched you.' in text, request
            assert 'synthetic steering' in text and 'swarm_message' not in text, request
            return ['Second worker finished.']

        with Provider(reply) as fixture:
            fixture.finish()
        self.assertEqual(result['delivery']['delivery'], {'second': 'queued'})
        self.assertEqual(result['error'], ['invalid_swarm', 'swarm.post: no member is named "missing"; members are first, second'])
        self.assertTrue(result['run']['id'].startswith('swarm_'))
        self.assertEqual(result['run']['board_posts'], 0)
        self.assertEqual(result['run']['id'], result['live']['id'])
        self.assertEqual(result['live']['status'], 'running')
        page = result['page']
        self.assertEqual(page['status'], 'finished')
        self.assertEqual(page['post_count'], 1)
        self.assertEqual(page['posts'], [
            {'id': result['delivery']['id'], 'from': 'parent', 'agent': '', 'to': ['second'],
             'message': 'synthetic steering', 'created_at': page['posts'][0]['created_at']},
        ])

    def test_cancel_script_never_launches_waiting_members(self):
        options = roster(20, 1, override=False)
        entered = threading.Event()
        release = threading.Event()
        status = []

        def reply(request, user):
            if user != PARENT:
                assert user == 'fake worker 01', user
                entered.set()
                assert release.wait(15), 'cancel did not settle'
                return [call('write_file', {'path': 'must-not-exist.txt', 'content': 'cancelled'}, 'late-write')]
            messages = request['messages']
            if any(m.get('tool_call_id') == 'cancel' for m in messages):
                status.append(json.loads(tool_content(request, 'cancel').strip().splitlines()[-1])['status'])
                release.set()
                return ['Parent finished.']
            if any(m.get('tool_call_id') == 'cell' for m in messages):
                assert entered.wait(8), 'first member did not launch'
                cell = json.loads(tool_content(request).strip().splitlines()[-1])
                assert cell['status'] in ('running', 'yielded'), cell
                return [call('cancel_script', {'cell_id': cell['cell_id']}, 'cancel')]
            return [script(f'await swarm.run({json.dumps(options)});', max_wait=1)]

        with Provider(reply) as fixture:
            try:
                fixture.finish()
                self.assertEqual(status, ['cancelled'])
                self.assertFalse((fixture.work / 'must-not-exist.txt').exists())
                self.assertEqual(Counter(user_message(r) for r in fixture.requests),
                                 {PARENT: 3, 'fake worker 01': 1})
            finally:
                release.set()

    def test_invalid_model_and_denied_agent_veto_entire_roster(self):
        candidates = [roster(2, 2, override=False) for _ in range(2)]
        candidates[0]['agents'][1]['model'] = 'not-a-provider:bad'
        candidates[1]['agents'][1]['agent'] = 'shell'
        result = []

        def reply(request, user):
            assert user == PARENT, f'rejected roster started a member: {user}'
            if not any(m['role'] == 'tool' for m in request['messages']):
                return [script('const errors = []; for (const options of '
                               f'{json.dumps(candidates)}) {{ try {{ await swarm.run(options); }} '
                               'catch (e) { errors.push(e.code); } } return errors;')]
            result.extend(cell_payload(request))
            return ['Parent finished.']

        with Provider(reply) as fixture:
            fixture.finish()
            self.assertEqual(len(fixture.requests), 2)
        self.assertEqual(result, ['invalid_swarm', 'invalid_swarm'])


if __name__ == '__main__':
    BINARY = str(Path(sys.argv.pop(1)).resolve(strict=True))
    unittest.main()
