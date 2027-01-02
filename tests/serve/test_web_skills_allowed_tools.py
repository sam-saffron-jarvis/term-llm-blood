#!/usr/bin/env python3
"""Skills with allowed-tools in serve web turns:
- Listed in /v1/skills and /v1/sessions/:id/skills
- Only the intersection of session tools and allowed-tools is offered for the skill turn
- Explicit empty allowed-tools: [] offers zero tools
- Disallowed tool calls attempted by the model are rejected without running (even with --yolo)
- Subsequent normal turns restore the full session tool set
Runs against both Blood and Go binaries."""

import json
import sys
from pathlib import Path

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import events, finish, text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn
from test_web_skills import http_req, install_skill, read_events_url, send_followup


def check_allowed_tools(binary: str) -> None:
    with Fixture(enabled=('read_file', 'grep', 'shell')) as fx:
        note_path = fx.workspace / 'note.txt'
        canary_path = fx.workspace / 'disallowed-ran.txt'
        note_path.write_text('ALLOWED_NOTE_4141\n', encoding='utf-8')

        observed_tools: dict[str, list[str]] = {}
        phase = {'step': ''}

        def handle(body, _idx):
            msgs = body.get('messages') or []
            last = msgs[-1] if msgs else {}
            offered = sorted(tool_names(body))
            tag = phase['step']

            if tag == 'baseline':
                observed_tools['baseline'] = offered
                return 'BASELINE_OK'

            if tag == 'read-only':
                observed_tools.setdefault('read-only', offered)
                if last.get('role') != 'tool':
                    # First call a disallowed tool (`shell`) to verify it never executes even under --yolo.
                    return ('tool', 'call_deny_shell', 'shell', {'command': f'echo BAD > {canary_path}'})
                tool_results = [str(m.get('content', '')) for m in msgs if m.get('role') == 'tool']
                if len(tool_results) == 1:
                    assert "allowed-tools" in tool_results[0], tool_results
                    return ('tool', 'call_ok_read', 'read_file', {'path': str(note_path)})
                assert 'ALLOWED_NOTE_4141' in tool_results[-1], tool_results
                return 'READ_ONLY_OK'

            if tag == 'no-tools':
                observed_tools.setdefault('no-tools', offered)
                if last.get('role') != 'tool':
                    return ('tool', 'call_deny_read', 'read_file', {'path': str(note_path)})
                tool_results = [str(m.get('content', '')) for m in msgs if m.get('role') == 'tool']
                assert "allowed-tools" in tool_results[-1], tool_results
                return 'NO_TOOLS_OK'

            if tag == 'multi-tools':
                observed_tools['multi-tools'] = offered
                return 'MULTI_TOOLS_OK'

            if tag == 'restored':
                observed_tools['restored'] = offered
                return 'RESTORED_OK'

            return f'UNEXPECTED:{tag}'

        with ScriptedProvider(handle) as peer:
            write_provider_config(fx, peer)
            install_skill(
                fx, 'read-only', 'Only read_file',
                'Read only $ARGUMENTS.\n',
                extra='allowed-tools: read_file',
            )
            install_skill(
                fx, 'no-tools', 'No tools permitted',
                'Answer without tools.\n',
                extra='allowed-tools: []',
            )
            install_skill(
                fx, 'multi-tools', 'Read and grep only',
                'Inspect with read_file and grep.\n',
                extra='allowed-tools: read_file, grep, nonexistent_tool',
            )

            proc, log_file, server = launch_unpinned(
                fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
            )
            try:
                # 1. Baseline turn: full developer tool set offered.
                phase['step'] = 'baseline'
                with send_turn(server, 'Hello', agent='developer', token=fx.token) as (_, resp):
                    sid = resp.headers['X-Session-ID']
                    rid = resp.headers['X-Response-ID']
                    finish(events(resp), 'response.completed')
                baseline = set(observed_tools['baseline'])
                assert {'read_file', 'grep', 'shell'} <= baseline, baseline

                # 2. Skills catalog includes allowed-tools skills.
                code, cat, _ = http_req('GET', f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid=sid)
                assert code == 200, (code, cat)
                listed = {s['name'] for s in cat.get('skills', [])}
                assert {'read-only', 'no-tools', 'multi-tools'} <= listed, listed

                # 3. Invoke `read-only` (allowed-tools: read_file).
                phase['step'] = 'read-only'
                code, acc, _ = http_req(
                    'POST', f'{server.url}/v1/sessions/{sid}/skills/invoke',
                    fx.token, sid=sid, payload={'name': 'read-only', 'arguments': 'note', 'client_message_id': 'at-1'},
                )
                assert code == 202, (code, acc)
                evs = read_events_url(server, acc['events_url'], sid, fx.token)
                assert 'READ_ONLY_OK' in text_of(evs), evs
                assert observed_tools['read-only'] == ['read_file'], observed_tools['read-only']
                assert not canary_path.exists(), 'disallowed shell tool must never execute'

                # 4. Invoke `no-tools` (allowed-tools: []).
                phase['step'] = 'no-tools'
                code, acc, _ = http_req(
                    'POST', f'{server.url}/v1/sessions/{sid}/skills/invoke',
                    fx.token, sid=sid, payload={'name': 'no-tools', 'client_message_id': 'at-2'},
                )
                assert code == 202, (code, acc)
                evs = read_events_url(server, acc['events_url'], sid, fx.token)
                assert 'NO_TOOLS_OK' in text_of(evs), evs
                assert observed_tools['no-tools'] == [], observed_tools['no-tools']

                # 5. Invoke `multi-tools` (allowed-tools: read_file, grep, nonexistent_tool).
                phase['step'] = 'multi-tools'
                code, acc, _ = http_req(
                    'POST', f'{server.url}/v1/sessions/{sid}/skills/invoke',
                    fx.token, sid=sid, payload={'name': 'multi-tools', 'client_message_id': 'at-3'},
                )
                assert code == 202, (code, acc)
                evs = read_events_url(server, acc['events_url'], sid, fx.token)
                assert 'MULTI_TOOLS_OK' in text_of(evs), evs
                assert observed_tools['multi-tools'] == ['grep', 'read_file'], observed_tools['multi-tools']

                # 6. Normal follow-up turn restores the full session tool set.
                phase['step'] = 'restored'
                evs = send_followup(server, sid, fx.token, 'Normal follow-up', acc['response_id'])
                assert 'RESTORED_OK' in text_of(evs), evs
                restored = set(observed_tools['restored'])
                assert {'read_file', 'grep', 'shell'} <= restored, restored
            finally:
                stop_proc(proc, log_file)


def main() -> int:
    binary = sys.argv[1] if len(sys.argv) > 1 else './term-llm'
    check_allowed_tools(binary)
    print('PASS: test_web_skills_allowed_tools')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
