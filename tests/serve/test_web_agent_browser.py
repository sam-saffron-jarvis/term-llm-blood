#!/usr/bin/env python3
"""A real Chromium bearer login and same-response, one-use approval journey."""

import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import (
    CONTINUE_PROMPT, DENY_ID, DENY_PROMPT, DENY_REPLY, Fixture, PLAIN_PROMPT,
    PLAIN_REPLY, READ_ID, READ_PROMPT, receipt, text_content,
)


WAIT = 6000
OPEN = 0x20


def request_path(request):
    return urlsplit(request.url).path


def restrict_browser(context, origin):
    allowed = urlsplit(origin)

    def http(route):
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) == (allowed.scheme, allowed.netloc):
            route.continue_()
        else:
            route.abort('blockedbyclient')

    def websocket(route):
        url = urlsplit(route.url)
        if url.scheme == 'ws' and url.netloc == allowed.netloc:
            route.connect_to_server()
        else:
            route.close(code=1008, reason='loopback fixture only')

    context.route('**/*', http)
    context.route_web_socket('**/*', websocket)


def screenshot(page, name):
    directory = os.environ.get('WEB_AGENT_SCREENSHOT_DIR')
    if directory:
        dest = Path(directory).resolve()
        stage = Path(__file__).resolve().parents[2]
        assert dest.is_relative_to(stage), 'WEB_AGENT_SCREENSHOT_DIR must be inside stage'
        dest.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=dest / (name + '.png'), timeout=WAIT)


def send(page, text):
    box = page.locator('#promptInput')
    box.fill(text)
    box.press('Enter')


def approval(page, target):
    modal = page.get_by_role('dialog').filter(has=page.locator('.approval-request'))
    expect(modal).to_be_visible(timeout=WAIT)
    details = modal.get_by_role('region', name='Request details')
    expect(details).to_contain_text(target.name, timeout=WAIT)
    expect(details).to_contain_text(str(target.parent), timeout=WAIT)
    expect(modal.get_by_role('radio', name=re.compile('Allow once', re.I))).to_be_checked(timeout=WAIT)
    expect(modal.get_by_role('radio')).to_have_count(1, timeout=WAIT)
    return modal


def assistant_text(page, text):
    answer = page.locator('article.message.assistant > .message-body > .markdown-body')
    expect(answer.filter(has_text=text).first).to_be_visible(timeout=WAIT)
    expect(page.locator('#sendBtn:not(.loading)')).to_be_visible(timeout=WAIT)


def selected_request(response, selector):
    url = urlsplit(response.url)
    params = parse_qs(url.query)
    return (url.path == '/chat/v1/sessions' and params.get('selected_only') == ['1']
            and params.get('selected_session') == [selector])


def state_path(session_id):
    return f'/chat/v1/sessions/{session_id}/state'


def pending(state):
    assert state['active_run'] is True, state
    response_id = state['active_response_id']
    approvals = state.get('pending_approvals') or [state['pending_approval']]
    prompt, = approvals
    approval_id = prompt['approval_id']
    assert response_id and approval_id
    return response_id, approval_id


def decide(page, modal, session_id, label, choice, expected_ids=None):
    path = f'/chat/v1/sessions/{session_id}/approval'
    with page.expect_response(lambda r: request_path(r.request) == path
                              and r.request.method == 'POST') as decision:
        modal.get_by_role('button', name=label, exact=True).click()
    response = decision.value
    assert response.ok, response.status
    body = response.request.post_data_json
    assert body['choice'] == choice and body.get('resume_auto') is False, body
    if expected_ids is not None:
        assert (body.get('response_id'), body.get('approval_id')) == expected_ids, body
    assert response.json()['outcome'] == ('accepted' if choice == 0 else 'denied')
    expect(modal).to_be_hidden(timeout=WAIT)


def observed_posts(requests, suffix):
    return [r for r in requests if r.method == 'POST' and request_path(r).endswith(suffix)]


def run_browser(page, server, fx):
    page.set_default_timeout(WAIT)
    requests = []
    page.on('request', lambda request: requests.append(request))
    page.goto(server.url.rstrip('/') + '/', wait_until='domcontentloaded')
    expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible(timeout=WAIT)
    page.get_by_label('Server token').fill(fx.token)
    page.get_by_role('button', name='Connect to server').click()
    expect(page.locator('.new-chat-agent-pinned .new-chat-project-value')).to_have_text(
        fx.agent, timeout=WAIT,
    )

    read_path = fx.read_path
    deny_path = fx.deny_path
    original_entries = sorted(p.name for p in fx.workspace.iterdir())
    with watch_effect(read_path, opens=True) as read_events, watch_effect(deny_path, opens=True) as deny_events:
        send(page, READ_PROMPT)
        first_modal = approval(page, read_path)
        page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
        chat_url = page.url
        selector = urlsplit(chat_url).path.rsplit('/', 1)[-1]
        token = {'Authorization': f'Bearer {fx.token}'}
        # Read-only native API observations establish the exact pending response
        # and approval IDs before document navigation closes the original SSE.
        base = server.url.rstrip('/')
        selected = page.request.get(
            f'{base}/v1/sessions?selected_only=1&include_transcript=1'
            f'&include_widget_status=1&selected_session={selector}',
            headers=token, max_redirects=0, timeout=WAIT,
        )
        assert selected.ok, selected.status
        identity = selected.json()['selected_session']
        session_id = identity['id']
        assert session_id and identity['agent'] == fx.agent, identity
        before = page.request.get(server.origin + state_path(session_id), headers=token,
                                  max_redirects=0, timeout=WAIT)
        assert before.ok, before.status
        pending_ids = pending(before.json())
        assert len(fx.requests) == 1 and not read_events()
        assert not observed_posts(requests, '/approval')
        expect(first_modal).to_be_visible(timeout=WAIT)

        with page.expect_response(lambda r: request_path(r.request) == state_path(session_id)
                                  and r.request.method == 'GET') as reload_state:
            page.reload(wait_until='domcontentloaded')
        assert reload_state.value.ok, reload_state.value.status
        assert pending(reload_state.value.json()) == pending_ids
        reloaded_modal = approval(page, read_path)
        assert page.url == chat_url
        assert len(fx.requests) == 1 and not read_events()
        assert not observed_posts(requests, '/approval')
        screenshot(page, 'pending-reloaded')

        decide(page, reloaded_modal, session_id, 'Approve', 0, pending_ids)
        assistant_text(page, fx.read_answer)
        assert read_events() == [OPEN], 'a single approval must open the requested file exactly once'
        assert len(fx.requests) == 2
        assert fx.read_value not in json.dumps(fx.requests[0])
        assert fx.read_value in receipt(fx.requests[1]['messages'], READ_ID, 'read_file',
                                        {'path': read_path.name})
        screenshot(page, 'approved')

        # Completion also fetches the selected session. Observe a *new* request
        # issued by the reloaded page, not the old document's in-flight response.
        start = len(requests)
        with page.expect_request(lambda r: selected_request(r, session_id)
                                 and any(q.is_navigation_request() for q in requests[start:])) as selected_after:
            page.reload(wait_until='domcontentloaded')
        selected_response = selected_after.value.response()
        assert selected_response and selected_response.ok
        after_identity = selected_response.json()['selected_session']
        assert (after_identity['id'], after_identity['agent']) == (session_id, fx.agent)
        assistant_text(page, fx.read_answer)
        assert page.url == chat_url and len(fx.requests) == 2 and not read_events()
        assert len(observed_posts(requests, '/approval')) == 1

        send(page, CONTINUE_PROMPT)
        assistant_text(page, fx.continue_answer)
        assert page.url == chat_url and len(fx.requests) == 3 and not read_events()
        continuation = fx.requests[2]
        assert any(m['role'] == 'assistant' and fx.read_value in text_content(m)
                   for m in continuation['messages'])

        send(page, DENY_PROMPT)
        deny_modal = approval(page, deny_path)
        assert len(fx.requests) == 4 and not deny_events()
        decide(page, deny_modal, session_id, 'Deny', 1)
        assistant_text(page, DENY_REPLY)
        assert len(fx.requests) == 5
        denied_result = receipt(fx.requests[4]['messages'], DENY_ID, 'read_file',
                                {'path': deny_path.name})
        assert fx.deny_value not in denied_result  # the fixture also requires a denial receipt
        assert not deny_events() and not read_events()
        assert sorted(p.name for p in fx.workspace.iterdir()) == original_entries
        assert page.url == chat_url
        screenshot(page, 'denied')

    assert len(observed_posts(requests, '/v1/responses')) == 3
    assert len(observed_posts(requests, '/approval')) == 2
    assert not observed_posts(requests, '/cancel')
    fx.assert_clean()


def run_baseline(page, server, fx):
    page.set_default_timeout(WAIT)
    page.goto(server.url + '/', wait_until='domcontentloaded')
    send(page, PLAIN_PROMPT)
    assistant_text(page, PLAIN_REPLY)
    page.wait_for_url(server.url + '/chat/1')
    page.reload(wait_until='domcontentloaded')
    assistant_text(page, PLAIN_REPLY)
    assert page.url == server.url + '/chat/1'
    assert fx.posts == 1


def browser_check(executable, *, baseline=False):
    options = dict(profile=False, auth=False, base='/ui') if baseline else {}
    screenshot_dir = os.environ.get('WEB_AGENT_SCREENSHOT_DIR')
    with Fixture() as fx, fx.serve(executable, **options) as server:
        # The Playwright Node driver, not Chromium, creates the temporary
        # browser profile. Give both the disposable home and temp directory.
        env = dict(fx.env)
        if screenshot_dir:
            env['WEB_AGENT_SCREENSHOT_DIR'] = screenshot_dir
        with patch.dict(os.environ, env, clear=True), sync_playwright() as playwright:
            chromium_check(playwright, server, fx, baseline)


def chromium_check(playwright, server, fx, baseline):
    browser = playwright.chromium.launch(
        executable_path='/usr/bin/chromium', headless=True, env=fx.env,
        args=['--no-sandbox', '--disable-background-networking', '--no-proxy-server',
              '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
    )
    try:
        context = browser.new_context(service_workers='block')
        try:
            restrict_browser(context, server.origin)
            run = run_baseline if baseline else run_browser
            run(context.new_page(), server, fx)
        finally:
            context.close()
    finally:
        browser.close()


def main(executable):
    browser_check(executable, baseline=True)
    browser_check(executable)
    print('OK: Chromium text-only baseline, bearer login, same pending approval after reload, single scoped read, '
          'same-session continuation, and denial without a file effect')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: test_web_agent_browser.py /absolute/path/to/term-llm')
    main(sys.argv[1])
