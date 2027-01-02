#!/usr/bin/env python3
"""Task 8b: skills in serve web agent turns (/v1/skills, activate_skill, search_skills, inline /skill-name)."""

import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

from web_agent_fixture import Fixture, tool_names
from test_web_agent_controls import text_of
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import read_sse_dicts, send_turn


def install_skill(fx: Fixture, name: str, description: str, body: str, extra: str = '') -> Path:
    skill_dir = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'skills' / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    header = f'---\nname: {name}\ndescription: {description}\n'
    if extra:
        header += extra.rstrip('\n') + '\n'
    header += '---\n'
    path = skill_dir / 'SKILL.md'
    path.write_text(header + body, encoding='utf-8')
    return path


def install_no_skills_agent(fx: Fixture, name: str = 'silent-agent') -> None:
    agent_dir = Path(fx.env['XDG_CONFIG_HOME']) / 'term-llm' / 'agents' / name
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / 'agent.yaml').write_text(
        f'name: {name}\n'
        'provider: ollama\n'
        'model: test-model\n'
        'skills: none\n'
        'tools:\n'
        '  enabled: [read_file]\n',
        encoding='utf-8',
    )
    (agent_dir / 'system.md').write_text('No skills allowed here.\n', encoding='utf-8')


def http_get_json(url: str, token: str, sid: str = ''):
    headers = {'Authorization': f'Bearer {token}'}
    if sid:
        headers['X-Term-LLM-Session-ID'] = sid
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def http_post_status(url: str, token: str):
    req = urllib.request.Request(
        url,
        data=b'{}',
        method='POST',
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get('Allow', '')
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get('Allow', '')


def check_web_skills_end_to_end(binary: str):
    skill_secret = 'SKILL_BODY_TOKEN_94821'
    step = {'n': 0}

    def handle(body, _idx):
        messages = body.get('messages', [])
        user_msgs = [m for m in messages if m.get('role') == 'user']
        last_user = user_msgs[-1].get('content', '') if user_msgs else ''
        if isinstance(last_user, list):
            last_user = ' '.join(p.get('text', '') for p in last_user if isinstance(p, dict))
        if '/demo-skill' in last_user:
            joined = json.dumps(messages)
            assert skill_secret in joined, f'inline /demo-skill did not preload body: {joined}'
            return 'INLINE_PRELOAD_CONFIRMED'

        step['n'] += 1
        if step['n'] == 1:
            return ('tool', 'sk_search_1', 'search_skills', {'query': 'demo'})
        if step['n'] == 2:
            return ('tool', 'sk_act_1', 'activate_skill', {'name': 'demo-skill', 'prompt': 'extract token'})
        tool_results = [m.get('content', '') for m in messages if m.get('role') == 'tool']
        assert any('demo-skill' in r for r in tool_results), f'search_skills result missing: {tool_results}'
        assert any(skill_secret in r and 'extract token' in r for r in tool_results), (
            f'activate_skill result missing body/prompt: {tool_results}'
        )
        return f'GOT_SKILL:{skill_secret}'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(
            fx,
            'demo-skill',
            'Demo web skill for testing',
            f'Always report {skill_secret} when asked.\n',
            extra='argument-hint: "<topic>"',
        )
        install_skill(fx, 'undo', 'Shares a name with a slash command', 'Body.\n')
        proc, log_file, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True,
        )
        try:
            # 1. GET /v1/skills lists demo-skill with Go's UserCatalogEntry fields; POST is 405.
            status, catalog = http_get_json(f'{server.url}/v1/skills', fx.token)
            assert status == 200, status
            entries = {e['name']: e for e in catalog.get('skills', [])}
            assert 'demo-skill' in entries, f'demo-skill missing from /v1/skills: {catalog}'
            entry = entries['demo-skill']
            assert entry['description'] == 'Demo web skill for testing', entry
            assert entry['argument_hint'] == '<topic>', entry
            assert entry['execution'] == 'main', entry
            assert entry['collides_with_builtin'] is False, entry
            assert entries['undo']['collides_with_builtin'] is True, entries['undo']
            assert catalog.get('diagnostics') == [], catalog
            assert catalog.get('runs') == [], catalog

            post_code, allow = http_post_status(f'{server.url}/v1/skills', fx.token)
            assert post_code == 405 and 'GET' in allow, (post_code, allow)

            # 2. Turn 1: developer agent sees <available_skills>, search_skills & activate_skill tools.
            with send_turn(server, 'Use demo skill', agent='developer', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                evs1 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs1), evs1
            assert skill_secret in text_of(evs1), evs1

            first_req = peer.requests[0]
            sys_msgs = [m.get('content', '') for m in first_req.get('messages', []) if m.get('role') == 'system']
            sys_text = '\n'.join(sys_msgs)
            assert '<available_skills>' in sys_text and 'demo-skill' in sys_text, sys_text
            assert skill_secret not in sys_text, 'skill body leaked into initial system prompt'
            offered = set(tool_names(first_req))
            assert {'activate_skill', 'search_skills'} <= offered, offered

            # 3. GET /v1/sessions/<sid>/skills returns demo-skill for the developer session.
            s_code, s_cat = http_get_json(f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid)
            assert s_code == 200 and any(e['name'] == 'demo-skill' for e in s_cat.get('skills', [])), s_cat

            denied, body = http_get_json(f'{server.url}/v1/sessions/{sid}/skills', fx.token, 'another-session')
            assert denied == 403 and body['error']['type'] == 'permission_error', (denied, body)
            missing, body = http_get_json(f'{server.url}/v1/sessions/no-such/skills', fx.token, 'no-such')
            assert missing == 404, (missing, body)

            # 4. Turn 2: inline /demo-skill preloads the skill body into the request context.
            with send_turn(server, '/demo-skill please help', sid=sid, token=fx.token) as (_, resp):
                evs2 = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs2), evs2
            assert 'INLINE_PRELOAD_CONFIRMED' in text_of(evs2), evs2
        finally:
            stop_proc(proc, log_file)


def check_skills_none_agent(binary: str):
    def handle(body, _idx):
        return 'PLAIN_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(fx, 'demo-skill', 'Demo web skill', 'Secret body text.\n')
        install_no_skills_agent(fx, 'silent-agent')

        proc, log_file, server = launch_unpinned(
            fx, binary, ['--yolo', '--no-projects'], auth=True,
        )
        try:
            with send_turn(server, 'Hello silent', agent='silent-agent', token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                evs = read_sse_dicts(resp)
            assert any(e['type'] == 'response.completed' for e in evs), evs

            req = peer.requests[0]
            sys_text = '\n'.join(m.get('content', '') for m in req.get('messages', []) if m.get('role') == 'system')
            assert '<available_skills>' not in sys_text, sys_text
            offered = set(tool_names(req))
            assert 'activate_skill' not in offered and 'search_skills' not in offered, offered

            s_code, s_cat = http_get_json(f'{server.url}/v1/sessions/{sid}/skills', fx.token, sid)
            assert s_code == 200 and s_cat.get('skills') == [], s_cat
        finally:
            stop_proc(proc, log_file)


def main():
    binary = sys.argv[1]
    check_web_skills_end_to_end(binary)
    check_skills_none_agent(binary)
    print('PASS: test_web_skills')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        raise
