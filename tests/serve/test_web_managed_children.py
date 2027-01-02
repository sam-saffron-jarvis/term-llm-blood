#!/usr/bin/env python3
"""Task 8a: managed children (spawn_agent, wait_agent, continue_agent, cancel_agent, list_agents) in serve web."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time

from web_agent_fixture import Fixture, receipt, tool_call, tool_names
from test_web_agent_controls import events, finish, json_request, request, text_of, until_prompt
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_model_switch_first_answer import read_sse_dicts, send_turn


class ScriptedProvider:
    """Routes parent vs child requests by system prompt / user prompt content."""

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
                with peer._lock:
                    idx = len(peer.requests)
                    peer.requests.append(body)
                reply = peer._handler_fn(body, idx)
                model = body.get('model', 'test-model')
                chunks = []
                if isinstance(reply, tuple) and reply[0] == 'tool':
                    _, call_id, name, args = reply
                    args_str = json.dumps(args, separators=(',', ':'))
                    chunks.append('data: ' + json.dumps({
                        'id': f'c-{idx}', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{
                            'index': 0, 'id': call_id, 'type': 'function',
                            'function': {'name': name, 'arguments': args_str},
                        }]}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': f'c-{idx}-end', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                    }) + '\n\n')
                else:
                    chunks.append('data: ' + json.dumps({
                        'id': f't-{idx}', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': reply}, 'finish_reason': None}],
                    }) + '\n\n')
                    chunks.append('data: ' + json.dumps({
                        'id': f't-{idx}-end', 'object': 'chat.completion.chunk',
                        'created': 1700000000, 'model': model,
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                    }) + '\n\n')
                chunks.append('data: [DONE]\n\n')
                raw = ''.join(chunks).encode()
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


def write_provider_config(fx, peer):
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
    model: test-model
    fast_model: test-model
    base_url: {peer.url}/v1
    api_key: fixture-key
serve:
  auto_title: false
''', encoding='utf-8')


def last_tool_result(messages, call_id):
    for m in reversed(messages):
        if m.get('role') == 'tool' and m.get('tool_call_id') == call_id:
            return m.get('content', '')
    return ''


def check_spawn_list_wait_and_continue(binary):
    secret = 'secret-' + secrets.token_hex(5)
    state = {'agent_id': '', 'parent_stage': 0}

    def handle(body, _idx):
        msgs = body.get('messages', [])
        sys_text = msgs[0].get('content', '') if msgs and msgs[0].get('role') == 'system' else ''
        all_text = json.dumps(msgs)
        is_child = len(msgs) > 1 and 'Inspect note.txt' in msgs[1].get('content', '')
        if is_child:
            # Child codebase agent: reads note.txt on first run, confirms on resume.
            if 'Double check.' in all_text:
                return f'Child resumed: confirmed {secret}'
            if last_tool_result(msgs, 'child_read'):
                content = last_tool_result(msgs, 'child_read')
                assert secret in content, content
                return f'Child read: {secret}'
            return ('tool', 'child_read', 'read_file', {'path': 'note.txt'})

        # Parent developer agent
        exposed = tool_names(body)
        for needed in ('spawn_agent', 'wait_agent', 'continue_agent', 'cancel_agent', 'list_agents'):
            assert needed in exposed, ('missing lifecycle tool', needed, exposed)

        if state['parent_stage'] == 0:
            state['parent_stage'] = 1
            return ('tool', 'p_spawn', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'Inspect note.txt',
                'label': 'Read note',
                'wait': 0,
            })
        if state['parent_stage'] == 1:
            raw_spawn = last_tool_result(msgs, 'p_spawn')
            assert raw_spawn.startswith('{'), ('spawn_agent returned error:', raw_spawn)
            spawn_out = json.loads(raw_spawn)
            assert 'agent_id' in spawn_out, ('spawn_agent error json:', spawn_out)
            state['agent_id'] = spawn_out['agent_id']
            assert state['agent_id'], spawn_out
            state['parent_stage'] = 2
            return ('tool', 'p_list', 'list_agents', {})
        if state['parent_stage'] == 2:
            list_out = json.loads(last_tool_result(msgs, 'p_list'))
            entries = list_out if isinstance(list_out, list) else list_out.get('agents', [])
            ids = [a['agent_id'] for a in entries]
            assert state['agent_id'] in ids, list_out
            state['parent_stage'] = 3
            return ('tool', 'p_wait', 'wait_agent', {
                'agent_ids': [state['agent_id']],
                'mode': 'collect',
            })
        if state['parent_stage'] == 3:
            wait_out = last_tool_result(msgs, 'p_wait')
            assert f'Child read: {secret}' in wait_out, wait_out
            state['parent_stage'] = 4
            return f'Parent collected: {secret}'
        if state['parent_stage'] == 4:
            # Turn 2: resume the stopped child via continue_agent!
            state['parent_stage'] = 5
            return ('tool', 'p_cont', 'continue_agent', {
                'agent_id': state['agent_id'],
                'instructions': 'Double check.',
            })
        cont_out = last_tool_result(msgs, 'p_cont')
        assert f'Child resumed: confirmed {secret}' in cont_out, cont_out
        return f'Parent continued: {secret}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        (fx.workspace / 'note.txt').write_text(f'value={secret}\n', encoding='utf-8')
        write_provider_config(fx, peer)
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Spawn a codebase child to read note.txt', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                done1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in done1), done1
            assert text_of(done1) == f'Parent collected: {secret}', done1

            # Turn 2 in the SAME session resumes the child from Turn 1!
            with send_turn(server, 'Continue that child agent.', sid=sid, token=fx.token) as (_, resp):
                done2 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in done2), done2
            assert text_of(done2) == f'Parent continued: {secret}', done2
        finally:
            stop_proc(proc, log_file)


def check_child_browser_approval_denial(binary):
    """Under --approval prompt, a child's write_file prompts the browser; denial prevents the write."""
    forbidden = 'denied-child-' + secrets.token_hex(4) + '.txt'
    stage = {'parent': 0}

    def handle(body, _idx):
        msgs = body.get('messages', [])
        first_user = msgs[1].get('content', '') if len(msgs) > 1 else ''
        if 'Write forbidden file' in first_user:
            res = last_tool_result(msgs, 'c_write')
            if res:
                return f'Child saw: {res}'
            return ('tool', 'c_write', 'write_file', {'path': forbidden, 'content': 'must-not-exist\n'})
        if stage['parent'] == 0:
            stage['parent'] = 1
            return ('tool', 'p_spawn_deny', 'spawn_agent', {
                'agent_name': 'developer',
                'prompt': 'Write forbidden file',
                'label': 'Attempt write',
            })
        return 'Parent finished after denied child write.'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--approval', 'prompt', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Delegate a write.', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid = resp.headers['X-Response-ID']
                stream = events(resp)
                prompt = until_prompt(stream)
                assert prompt.get('is_write') is True, prompt
                assert forbidden in prompt.get('path', ''), prompt
                choices = {item['choice']: item['index'] for item in prompt['options']}
                json_request(
                    server, 'POST', f'/v1/sessions/{sid}/approval',
                    payload={'approval_id': prompt['approval_id'], 'response_id': rid,
                             'choice': choices['deny'], 'resume_auto': False},
                    sid=sid, token=fx.token,
                )
                done = finish(stream, 'response.completed')
            assert text_of(done) == 'Parent finished after denied child write.', done
            assert not (fx.workspace / forbidden).exists(), 'denied child write_file created file!'
        finally:
            stop_proc(proc, log_file)


def check_nonblocking_state_and_cancel_child(binary):
    """While a managed child runs, /state responds promptly and cancel stops the child."""
    child_entered = threading.Event()
    child_release = threading.Event()
    stage = {'parent': 0}

    def handle(body, _idx):
        msgs = body.get('messages', [])
        first_user = msgs[1].get('content', '') if len(msgs) > 1 else ''
        if 'Slow child task' in first_user:
            child_entered.set()
            child_release.wait(10)
            return 'slow done'
        if stage['parent'] == 0:
            stage['parent'] = 1
            return ('tool', 'p_slow', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'Slow child task',
                'label': 'Slow child',
            })
        return 'should not finish'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            evs = []
            holder = {}

            def run_parent():
                with send_turn(server, 'Run slow child.', agent='developer', token=fx.token) as (_, resp):
                    holder['sid'] = resp.headers['X-Session-ID']
                    holder['rid'] = resp.headers['X-Response-ID']
                    for ev in events(resp):
                        if isinstance(ev, dict) and 'type' in ev:
                            evs.append(ev)

            t = threading.Thread(target=run_parent, daemon=True)
            t.start()
            assert child_entered.wait(8), 'managed child never reached provider'
            sid, rid = holder['sid'], holder['rid']

            t0 = time.monotonic()
            st = json_request(server, 'GET', f'/v1/sessions/{sid}/state', sid=sid, token=fx.token)
            assert st.get('active_response_id') == rid and (time.monotonic() - t0) < 1.0, st

            t1 = time.monotonic()
            json_request(server, 'POST', f'/v1/responses/{rid}/cancel', payload={}, sid=sid, token=fx.token)
            assert (time.monotonic() - t1) < 1.0

            t.join(timeout=6)
            assert not t.is_alive(), 'parent turn did not cancel promptly while child ran'
            assert any(e['type'] == 'response.cancelled' for e in evs), evs
        finally:
            child_release.set()
            stop_proc(proc, log_file)


def check_parent_model_rules_for_web_children(binary):
    """Go 3a2892f91: web children inherit parent active provider/model and must
    obey the parent agent's allowed_models ceiling."""
    seen_models = []

    def handle(body, _n):
        msgs = body.get('messages') or []
        model = body.get('model') or ''
        user_texts = [m.get('content', '') for m in msgs if m.get('role') == 'user']
        if any('CHILD_OK_TASK' in str(u) for u in user_texts):
            seen_models.append(('child_ok', model))
            return 'CHILD_OK_DONE'
        if any('CHILD_BLOCKED_TASK' in str(u) for u in user_texts):
            seen_models.append(('child_blocked', model))
            return 'SHOULD_NOT_RUN'
        if not any(m.get('role') == 'tool' for m in msgs):
            return ('tool', 'call_blocked', 'spawn_agent', {
                'agent_name': 'codebase',
                'prompt': 'CHILD_BLOCKED_TASK',
                'model': 'ollama:blocked-model',
                'wait': 15,
            })
        tool_msgs = [m for m in msgs if m.get('role') == 'tool']
        if len(tool_msgs) == 1:
            return ('tool', 'call_ok', 'spawn_agent', {
                'agent_name': 'developer',
                'prompt': 'CHILD_OK_TASK',
                'wait': 15,
            })
        return 'PARENT_DONE ' + tool_msgs[0].get('content', '') + ' || ' + tool_msgs[1].get('content', '')

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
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
    base_url: {peer.url}/v1
    api_key: synthetic-key
    model: allowed-model
    allowed_models: [allowed-model, blocked-model]
agents:
  preferences:
    developer:
      allowed_models: [ollama:allowed-model]
serve:
  auto_title: false
''', encoding='utf-8')
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Test parent model rules.', agent='developer', token=fx.token) as (_, resp):
                evs = finish(events(resp), 'response.completed')
            text = ''.join(e.get('delta', '') for e in evs if e.get('type') == 'response.output_text.delta')
            assert 'CHILD_OK_DONE' in text, text
            assert 'SHOULD_NOT_RUN' not in text, text
            assert seen_models == [('child_ok', 'allowed-model')], seen_models
        finally:
            stop_proc(proc, log_file)


def main():
    binary = Path(sys.argv[1]).resolve()
    check_spawn_list_wait_and_continue(binary)
    check_child_browser_approval_denial(binary)
    check_nonblocking_state_and_cancel_child(binary)
    check_parent_model_rules_for_web_children(binary)
    print('web managed children ok')


if __name__ == '__main__':
    main()
