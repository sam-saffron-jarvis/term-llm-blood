#!/usr/bin/env python3
"""Stock Chromium UI: consent, detached receipt, notice, and exact readback.

The only actions that change server state are real composer/approval clicks.
The native history GET, synthetic provider transcripts, and inotify are independent
observations, not substitutes for the actual frontend or filesystem read.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import receipt, text_content
from queue_agent_fixture import (
    CHILD_AGENT, CHILD_ARGS, CHILD_READ_ID, CONTINUE_PROMPT, Fixture, QUEUE_PROMPT, WAIT_PROMPT,
)
from test_web_agent_browser import OPEN, WAIT, assistant_text, observed_posts, pending, restrict_browser
from test_web_uploads_browser import login, send
from test_web_delegation_browser import decide


@contextmanager
def chromium(fx, server):
    # Playwright's driver inherits the fixture TMPDIR too; it creates the
    # Chromium profile, and long Unix socket paths break Chromium startup.
    with patch.dict(os.environ, fx.env, clear=True), sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path='/usr/bin/chromium', headless=True, env=fx.env,
            timeout=WAIT, args=[
                '--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
            ],
        )
        try:
            context = browser.new_context(service_workers='block')
            try:
                restrict_browser(context, server.origin)
                page = context.new_page()
                page.set_default_timeout(WAIT)
                yield page
            finally:
                context.close()
        finally:
            browser.close()


def capture(page, directory, name):
    if not directory:
        return
    stage = Path(__file__).resolve().parents[2]
    dest = (Path(directory) / f'queue-{name}.png').resolve()
    assert dest.is_relative_to(stage), 'QUEUE_AGENT_SCREENSHOT_DIR must be inside stage'
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Do not overwrite a capture or other existing file.
    with dest.open('xb') as out:
        out.write(page.screenshot(timeout=WAIT))


def approval_title(*, scope=False):
    action = 'read the workspace' if scope else 'run'
    return f'Allow background worker {CHILD_AGENT} to {action}?'


def scope_once(page, fx, *, scope=False):
    modal = page.get_by_role('dialog', name=approval_title(scope=scope), exact=True)
    expect(modal).to_be_visible(timeout=WAIT)
    expect(modal.get_by_role('radio', name=re.compile(r'^Allow once\b', re.I))).to_be_checked()
    expect(modal.get_by_role('radio')).to_have_count(1)
    details = modal.get_by_role('region', name='Request details')
    for disclosed in (CHILD_AGENT, fx.queue_args['model'], fx.queue_args['prompt'], str(fx.workspace)):
        expect(details).to_contain_text(disclosed)
    if scope:
        expect(details).to_contain_text(f'Read-only workspace (physical, exact): {fx.workspace}')
        expect(details).to_contain_text('Permitted tool: read_file only')
    expect(details).not_to_contain_text(fx.child_value)
    return modal


def history(page, server, fx, selector, *, timeout=WAIT):
    response = page.request.get(
        f'{server.url}/v1/sessions?selected_only=1&include_transcript=1&selected_session={selector}',
        headers={'Authorization': f'Bearer {fx.token}'}, max_redirects=0, timeout=timeout,
    )
    assert response.ok, response.status
    data = response.json()
    identity = data['selected_session']
    assert identity['id'] and identity['agent'] == fx.agent, identity
    return identity['id'], data['selected_transcript']['bodies']['messages']


def notices(messages):
    return [message for message in messages if message['role'] == 'job-notice']


def wait_for_saved_notice(page, server, fx, selector, session_id):
    # Completion does not require a foreground model turn. Give the scheduler
    # time to commit, then reopen the real transcript; never inject/simulate SSE.
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        owner, messages = history(page, server, fx, selector, timeout=1500)
        assert owner == session_id
        rows = notices(messages)
        if rows:
            assert messages[-1] == rows[0], 'notice was placed before the already completed second turn'
            return rows
        time.sleep(0.075)
    raise AssertionError('background worker produced no saved terminal notice')


def terminal_notice(page, fx, *, status='succeeded'):
    card = page.locator('article.message.job-notice')
    expect(card).to_have_count(1, timeout=WAIT)
    expect(card).to_be_visible()
    button = card.get_by_role('button', name=f'Queued job {status} · {CHILD_AGENT}', exact=True)
    expect(button).to_be_visible()
    if button.get_attribute('aria-expanded') == 'false':
        button.click()
    expect(button).to_have_attribute('aria-expanded', 'true')
    expect(card).to_contain_text(fx.run_id)
    expect(card).to_contain_text('wait_for_jobs')
    expect(card).not_to_contain_text(fx.child_value)
    return card


def answer_once(page, text):
    paragraphs = text.split('\n\n')
    assistant_text(page, paragraphs[0])
    answers = page.locator('article.message.assistant > .message-body > .markdown-body')
    answer = answers.filter(has_text=paragraphs[0])
    expect(answer).to_have_count(1)
    if len(paragraphs) > 1:
        # Markdown emits separate paragraphs, not a text node with blank lines.
        expect(answer.locator(':scope > p')).to_have_text(paragraphs)


def journey(page, server, fx, screenshots):
    requests = []
    page.on('request', lambda request: requests.append(request))
    login(page, server, fx)
    notice = page.locator('article.message.job-notice')
    with watch_effect(fx.child_path, opens=True) as child_events:
        send(page, QUEUE_PROMPT)
        launch = scope_once(page, fx)
        page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
        chat_url = page.url
        selector = urlsplit(chat_url).path.rsplit('/', 1)[-1]
        session_id, _ = history(page, server, fx, selector)
        assert not fx.child_requests and not child_events(), 'worker ran before launch consent'
        assert not observed_posts(requests, '/approval')
        expect(notice).to_have_count(0)
        capture(page, screenshots, 'launch-consent')
        launch_decision = decide(page, launch)

        scope_once(page, fx, scope=True)
        assert not fx.child_requests and not child_events(), 'worker ran before read-scope consent'
        state_url = f'{server.url}/v1/sessions/{session_id}/state'
        before = page.request.get(state_url, headers={'Authorization': f'Bearer {fx.token}'},
                                  max_redirects=0, timeout=WAIT)
        assert before.ok, before.status
        parent_id, scope_id = pending(before.json())
        assert parent_id == launch_decision[1] and scope_id != launch_decision[2]
        with page.expect_response(lambda r: r.url == state_url and r.request.method == 'GET') as reopened:
            page.reload(wait_until='domcontentloaded')
        assert reopened.value.ok and pending(reopened.value.json()) == (parent_id, scope_id)
        scope = scope_once(page, fx, scope=True)
        assert len(fx.parent_requests) == 1 and not fx.child_requests and not child_events()
        capture(page, screenshots, 'read-scope-reopened')
        scope_decision = decide(page, scope)
        assert scope_decision == (launch_decision[0], parent_id, scope_id)

        fx.wait_held()
        assistant_text(page, 'Background worker queued. Exact run ID:')
        answer_once(page, fx.queue_answer)
        assert re.fullmatch(r'run_[0-9a-f]{24}', fx.run_id) and fx.run_id in fx.queue_answer
        assert re.fullmatch(r'job_[0-9a-f]{24}', fx.job_id)
        assert len(fx.child_requests) == 1 and not child_events()
        assert fx.child_value not in json.dumps(fx.requests), 'withheld bytes reached provider before read'
        expect(notice).to_have_count(0)
        capture(page, screenshots, 'foreground-done-worker-held')

        # Closing the original document/SSE after the receipt must not stop or
        # relaunch the worker. A new foreground turn must finish while held.
        page.reload(wait_until='domcontentloaded')
        answer_once(page, fx.queue_answer)
        assert page.url == chat_url and len(fx.parent_requests) == 2
        send(page, CONTINUE_PROMPT)
        answer_once(page, fx.continue_answer)
        assert page.url == chat_url and len(fx.parent_requests) == 3
        assert len(fx.child_requests) == 1 and not child_events()
        expect(notice).to_have_count(0)
        _, messages = history(page, server, fx, selector)
        assert not notices(messages), 'foreground completion was misreported as background completion'
        assert fx.child_value not in json.dumps(fx.requests)
        fx.wait_held()  # still on the original held connection after reload and continuation
        fx.release_child()

        saved = wait_for_saved_notice(page, server, fx, selector, session_id)
        row, = saved
        part, = [part for part in row['parts'] if part['type'] == 'job_notification']
        details = part['job_notification']
        assert (details['run_id'], details['job_id'], details['agent'], details['status']) == (
            fx.run_id, fx.job_id, CHILD_AGENT, 'succeeded',
        )
        assert fx.child_value not in json.dumps(saved), 'a notice leaked the full result'
        assert child_events() == [OPEN], 'worker did not open exactly the approved fixture file once'
        assert len(fx.child_requests) == 2 and len(fx.parent_requests) == 3
        read = receipt(fx.child_requests[-1]['messages'], CHILD_READ_ID, 'read_file', CHILD_ARGS)
        assert read.strip() == f'2: {fx.child_value}'

        page.reload(wait_until='domcontentloaded')
        terminal_notice(page, fx)
        answer_once(page, fx.continue_answer)
        capture(page, screenshots, 'terminal-notice')
        assert page.url == chat_url and not child_events()
        send(page, WAIT_PROMPT)
        assistant_text(page, f'Exact completed run {fx.run_id} returned:')
        answer_once(page, fx.wait_answer)
        assert fx.child_value in fx.wait_answer
        assert page.url == chat_url and not child_events(), 'readback reran the worker'
        assert len(fx.child_requests) == 2 and len(fx.parent_requests) == 5
        # The added turn gets the full result via its own paired wait_for_jobs
        # receipt, not by injecting a notice or worker result into the prompt.
        assert fx.child_value not in json.dumps(fx.parent_requests[:-1])
        provider_messages = fx.parent_requests[-1]['messages']
        current = max(i for i, m in enumerate(provider_messages) if m['role'] == 'user')
        turn = provider_messages[current:]
        assert text_content(turn[0]) == WAIT_PROMPT
        tool_id, = [m['tool_call_id'] for m in turn if m['role'] == 'tool']
        result, = json.loads(receipt(turn, tool_id, 'wait_for_jobs', fx.wait_args))
        assert result == fx.wait_receipt and result['response'] == fx.child_answer
        sent = fx.requests

        page.reload(wait_until='domcontentloaded')
        answer_once(page, fx.queue_answer)
        answer_once(page, fx.continue_answer)
        answer_once(page, fx.wait_answer)
        terminal_notice(page, fx)
        owner, final_messages = history(page, server, fx, selector)
        assert owner == session_id and notices(final_messages) == saved
        assert page.url == chat_url and not child_events() and fx.requests == sent
        capture(page, screenshots, 'exact-readback-reopened')
        fx.assert_clean()

    turns = observed_posts(requests, '/v1/responses')
    approvals = observed_posts(requests, '/approval')
    assert len(turns) == 3 and len(approvals) == 2
    assert all(r.header_value('authorization') == f'Bearer {fx.token}' for r in turns + approvals)
    assert not observed_posts(requests, '/cancel')


def main(executable):
    screenshots = os.environ.get('QUEUE_AGENT_SCREENSHOT_DIR')
    with Fixture(hold_child='before_read') as fx, fx.serve(executable) as server:
        with chromium(fx, server) as page:
            journey(page, server, fx, screenshots)
    print('OK: Chromium scoped consent, detached receipt and second turn, one saved notice, exact readback without replay')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: test_queue_agent_browser.py /absolute/path/to/term-llm')
    main(sys.argv[1])
