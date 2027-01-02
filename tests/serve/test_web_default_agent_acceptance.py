#!/usr/bin/env python3
"""Acceptance test (Task 6): default agent edits a file and runs a shell command in one turn.

Uses a throwaway home and fake OpenAI-compatible provider, starts `serve web`
with `--default-agent developer --approval prompt --no-projects`, drives a real
Chromium browser via Playwright, reloads the page both MID-TURN (while a shell
command is executing) and AFTER completion, and verifies that workspace files,
tool results, and the persisted/rendered transcript match Go `term-llm`.
"""

import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web_agent_fixture import Fixture, receipt, tool_call
from test_web_agent_browser import assistant_text, restrict_browser, send
from test_web_agent_controls import json_request


WAIT = 10000


def launch_default_agent_server(fx, binary):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    base = '/chat'
    args = [
        str(binary), 'serve', 'web', '--host', '127.0.0.1', '--port', str(port),
        '--base-path', base, '--no-search', '--auth', 'bearer', '--token', fx.token,
        '--default-agent', 'developer', '--approval', 'prompt', '--no-projects',
    ]
    log_path = fx.root / f'serve-accept-{port}.log'
    log_file = log_path.open('wb')
    proc = subprocess.Popen(
        args, cwd=fx.workspace, env=fx.env,
        stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
    )
    deadline = time.monotonic() + 10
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
        log_path.read_text(errors='replace')[-2000:].replace(fx.token, '[token]'),
    )
    origin = f'http://127.0.0.1:{port}'
    return proc, log_file, SimpleNamespace(
        port=port, origin=origin, base=base, url=origin + base, token=fx.token,
    )


def stop_server(proc, log_file):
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


def approve_modal(page, expected_fragment, *, wait_hidden=False):
    modal = page.get_by_role('dialog').filter(has=page.locator('.approval-request'))
    expect(modal).to_be_visible(timeout=WAIT)
    details = modal.get_by_role('region', name='Request details')
    expect(details).to_contain_text(expected_fragment, timeout=WAIT)
    # Select "Allow once" if multiple radios exist (Go offers Allow once / Allow this session).
    once = modal.get_by_role('radio', name=re.compile(r'Allow once', re.I))
    if once.count() > 0:
        once.first.check()
    with page.expect_response(
        lambda r: r.request.method == 'POST' and urlsplit(r.url).path.endswith('/approval')
    ) as dec:
        modal.get_by_role('button', name='Approve', exact=True).click()
    assert dec.value.ok, (dec.value.status, dec.value.text())
    if wait_hidden:
        expect(modal).to_be_hidden(timeout=WAIT)


def run_acceptance(binary, label):
    note_name = 'target.txt'
    proof_name = 'proof.txt'
    initial_text = 'status: pending\n'
    updated_text = 'status: updated-by-developer\n'
    shell_cmd = f'sleep 0.9; cp {note_name} {proof_name} && cat {proof_name}'
    user_prompt = 'Edit target.txt and verify it with a shell command.'
    final_answer = 'Edited target.txt and verified proof.txt: status: updated-by-developer.'

    observed_tool_results = {}
    shell_started = threading.Event()

    def peer(body, index):
        if index == 0:
            return tool_call('call_edit', 'edit_file', {
                'path': note_name,
                'old_text': 'status: pending',
                'new_text': 'status: updated-by-developer',
            })
        if index == 1:
            edit_res = receipt(body['messages'], 'call_edit', 'edit_file', {
                'path': note_name,
                'old_text': 'status: pending',
                'new_text': 'status: updated-by-developer',
            })
            observed_tool_results['edit_file'] = edit_res
            return tool_call('call_shell', 'shell', {'command': shell_cmd})
        if index == 2:
            shell_res = receipt(body['messages'], 'call_shell', 'shell', {'command': shell_cmd})
            observed_tool_results['shell'] = shell_res
            return final_answer
        raise AssertionError(f'{label}: unexpected provider round {index}')

    with Fixture(peer, enabled=('read_file',)) as fx:
        (fx.workspace / note_name).write_text(initial_text, encoding='utf-8')
        proc, log_file, server = launch_default_agent_server(fx, binary)
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path='/usr/bin/chromium', headless=True, env=fx.env,
                    args=['--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                          '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
                )
                context = browser.new_context(viewport={'width': 1280, 'height': 800}, service_workers='block')
                restrict_browser(context, server.origin)
                page = context.new_page()
                page.set_default_timeout(WAIT)
                try:
                    page.goto(server.url.rstrip('/') + '/', wait_until='domcontentloaded')
                    expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible(timeout=WAIT)
                    page.get_by_label('Server token').fill(fx.token)
                    page.get_by_role('button', name='Connect to server').click()
                    expect(page.locator('#promptInput')).to_be_visible(timeout=WAIT)

                    # Send prompt in a new session (default agent `developer` is pre-selected).
                    with page.expect_response(
                        lambda r: r.request.method == 'POST' and urlsplit(r.url).path == '/chat/v1/responses'
                    ) as started:
                        send(page, user_prompt)
                    init_resp = started.value
                    assert init_resp.ok, (label, init_resp.status)
                    sid = init_resp.headers['x-session-id']
                    rid = init_resp.headers['x-response-id']
                    assert sid and rid, (label, init_resp.headers)

                    # 1. Approve edit_file (not yet applied before approval).
                    # Go prompts for the workspace dir; Blood displays the full file path inside it.
                    assert (fx.workspace / note_name).read_text(encoding='utf-8') == initial_text
                    approve_modal(page, str(fx.workspace))

                    # 2. Approve shell command, then IMMEDIATELY reload the page MID-TURN
                    # while `sleep 0.9; cp ...` is actively executing!
                    approve_modal(page, 'sleep 0.9', wait_hidden=True)
                    # Wait briefly so URL has navigated to /chat/chat/N and shell is running.
                    page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'), timeout=WAIT)
                    chat_url = page.url

                    # Mid-turn reload while shell is running!
                    t0 = time.monotonic()
                    page.reload(wait_until='domcontentloaded')
                    reload_elapsed = time.monotonic() - t0
                    assert reload_elapsed < 4.0, (label, 'mid-turn reload stalled', reload_elapsed)

                    # Wait for turn to finish after reattaching from mid-turn reload.
                    assistant_text(page, final_answer)
                    assert page.url == chat_url, (label, page.url, chat_url)

                    # First post-turn reload: persisted transcript must render identically.
                    page.reload(wait_until='domcontentloaded')
                    assistant_text(page, final_answer)
                    expect(page.locator('article.message.user')).to_contain_text(user_prompt, timeout=WAIT)
                    first_reload_dom = page.locator('article.message.assistant').last.inner_text()

                    # Second post-turn reload: transcript, tool results, and files stay identical.
                    page.reload(wait_until='domcontentloaded')
                    assistant_text(page, final_answer)
                    expect(page.locator('article.message.user')).to_contain_text(user_prompt, timeout=WAIT)
                    second_reload_dom = page.locator('article.message.assistant').last.inner_text()
                    assert second_reload_dom == first_reload_dom, (label, first_reload_dom, second_reload_dom)
                finally:
                    context.close()
                    browser.close()

            # Inspect persisted transcript twice (matching post-turn reload stability).
            boot = json_request(
                server, 'GET',
                f'/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}',
                sid=sid, token=fx.token,
            )
            boot2 = json_request(
                server, 'GET',
                f'/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}',
                sid=sid, token=fx.token,
            )
            assert boot == boot2, (label, 'persisted transcript changed across reloads', boot, boot2)
            sel = boot.get('selected_session', {})
            assert sel.get('id') == sid, (label, boot)
            assert sel.get('agent') == 'developer', (label, sel)

            raw_tr = boot.get('selected_transcript') or {}
            messages = (raw_tr.get('bodies') or {}).get('messages') or []

            def msg_text(m):
                parts = m.get('parts') or []
                return ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and p.get('type') == 'text')

            def tool_calls(msgs):
                out = []
                for m in msgs:
                    for p in (m.get('parts') or []):
                        if isinstance(p, dict) and p.get('type') in ('tool_call', 'tool_activity'):
                            raw_args = p.get('tool_arguments') or '{}'
                            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                            out.append((p.get('tool_call_id'), p.get('tool_name'), parsed))
                return out

            user_texts = [msg_text(m) for m in messages if m.get('role') == 'user']
            asst_texts = [msg_text(m) for m in messages if m.get('role') == 'assistant' and msg_text(m).strip()]
            calls = tool_calls(messages)
            assert user_texts and user_prompt in user_texts[0], (label, raw_tr)
            assert asst_texts and final_answer in asst_texts[-1], (label, raw_tr)
            assert calls == [
                ('call_edit', 'edit_file', {
                    'path': note_name,
                    'old_text': 'status: pending',
                    'new_text': 'status: updated-by-developer',
                }),
                ('call_shell', 'shell', {'command': shell_cmd}),
            ], (label, calls, raw_tr)

            files = {
                note_name: (fx.workspace / note_name).read_text(encoding='utf-8'),
                proof_name: (fx.workspace / proof_name).read_text(encoding='utf-8'),
            }
            assert files[note_name] == updated_text, (label, files)
            assert files[proof_name] == updated_text, (label, files)

            assert 'edit_file' in observed_tool_results, (label, observed_tool_results)
            assert 'shell' in observed_tool_results, (label, observed_tool_results)
            assert 'status: updated-by-developer' in observed_tool_results['shell'], (label, observed_tool_results)
            assert 'exit_code: 0' in observed_tool_results['shell'], (label, observed_tool_results)

            return {
                'files': files,
                'tool_results': observed_tool_results,
                'user_text': user_texts[0].strip(),
                'assistant_text': asst_texts[-1].strip(),
                'agent': sel.get('agent'),
                'tool_calls': calls,
                'transcript': raw_tr,
            }
        finally:
            stop_server(proc, log_file)


def main():
    binary = Path(sys.argv[1]).resolve()
    blood = run_acceptance(binary, 'blood')

    go_env = os.environ.get('GO_TERM_LLM', '')
    go_bin = Path(go_env).resolve() if go_env else None
    if go_bin and go_bin.is_file() and go_bin != binary:
        go = run_acceptance(go_bin, 'go')
        assert blood['files'] == go['files'], ('files mismatch', blood['files'], go['files'])
        assert blood['agent'] == go['agent'], ('agent mismatch', blood['agent'], go['agent'])
        assert blood['user_text'] == go['user_text'], ('user text mismatch', blood['user_text'], go['user_text'])
        assert blood['assistant_text'] == go['assistant_text'], (
            'assistant text mismatch', blood['assistant_text'], go['assistant_text']
        )
        assert blood['tool_calls'] == go['tool_calls'], (
            'tool calls mismatch', blood['tool_calls'], go['tool_calls']
        )
        # Compare normalized shell tool result (stdout + exit_code) and edit_file success.
        assert 'status: updated-by-developer' in go['tool_results']['shell'], go['tool_results']
        assert blood['tool_results']['shell'].strip() == go['tool_results']['shell'].strip(), (
            'shell tool result mismatch', blood['tool_results']['shell'], go['tool_results']['shell']
        )
        # Both should record successful edit_file results.
        assert 'error' not in blood['tool_results']['edit_file'].lower(), blood['tool_results']['edit_file']
        assert 'error' not in go['tool_results']['edit_file'].lower(), go['tool_results']['edit_file']
        print('default agent mid-turn + post-turn reload acceptance matches Go ok')
    else:
        print('default agent mid-turn + post-turn reload acceptance ok')


if __name__ == '__main__':
    main()
