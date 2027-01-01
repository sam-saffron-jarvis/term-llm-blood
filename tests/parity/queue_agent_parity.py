#!/usr/bin/env python3
"""Real Chromium differential: queue_agent_parity.py ABS_BINARY go|previous|current.

Both positive modes use the same installed agents, prompts, loopback peer and
withheld file evidence. Go mounts its jobs API and can automatically continue
a session on notification; the current build uses a private scheduler, two per-run consents
and a display-only notice. The previous build must not start the named worker for this call.
"""

import argparse
import os
from pathlib import Path
import re
import time
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import last_user, tool_call, tool_names
from queue_agent_fixture import (
    CHILD_AGENT, CONTINUE_PROMPT, QUEUE_ID, QUEUE_PROMPT, WAIT_PROMPT, Fixture,
)
from test_web_agent_browser import assistant_text, restrict_browser, send
from web_delegation_parity import approve, approval


WAIT = 7000
OPEN = 0x20
CHAT = re.compile(r'/chat/chat/[1-9][0-9]*$')


class ParityFixture(Fixture):
    def __init__(self, mode):
        self.mode = mode
        super().__init__(go=(mode == 'go'), hold_child='before_read')

    def argv(self, executable, **kwargs):
        args = super().argv(executable, **kwargs)
        if self.mode == 'go':
            # Real upstream scheduler and web session store share a single
            # loopback listener. No mock jobs endpoints or notification callbacks.
            args.insert(args.index('web') + 1, 'jobs')
            # Upstream queue_agent has no per-run read grant and the native
            # jobs process is noninteractive. The operator allowlists just
            # the same disposable root, read-only, at pinned Go startup.
            args.extend(('--read-dir', str(self.workspace)))
        return args

    def reply(self, body, index):
        if self.mode == 'previous':
            assert index == 0 and last_user(body) == QUEUE_PROMPT, 'unexpected prior inference'
            assert {'queue_agent', 'wait_for_jobs'}.isdisjoint(tool_names(body))
            # Still send the identical call: absence from advertised tools alone
            # cannot show that the previous executable rejects execution.
            return tool_call(QUEUE_ID, 'queue_agent', self.queue_args)
        return super().reply(body, index)


def connect(page, server, fx):
    page.set_default_timeout(WAIT)
    page.goto(server.url + '/', wait_until='domcontentloaded')
    expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible()
    page.get_by_label('Server token').fill(fx.token)
    page.get_by_role('button', name='Connect to server').click()
    expect(page.locator('.new-chat-agent-pinned .new-chat-project-value')).to_have_text(fx.agent)
    assert not fx.requests, 'opening the draft contacted the provider'


def approve_current(page, fx, *, reader):
    dialog = approval(page)
    question = 'to read the workspace?' if reader else 'to run?'
    expect(dialog.get_by_role('heading', name=f'Allow background worker {CHILD_AGENT} {question}')).to_be_visible()
    details = dialog.get_by_role('region', name='Request details')
    for value in (CHILD_AGENT, fx.queue_args['model'], str(fx.workspace), fx.queue_args['prompt']):
        expect(details).to_contain_text(value)
    if reader:
        expect(details).to_contain_text(f'Read-only workspace (physical, exact): {fx.workspace}')
        expect(details).to_contain_text('Permitted tool: read_file only')
    expect(details).not_to_contain_text(fx.child_value)
    approve(page, 'current', fx.workspace)


def prior(page, initial, server, fx, opened):
    expect(page.locator('#sendBtn:not(.loading)')).to_be_visible(timeout=WAIT)
    cursor = initial.headers['x-response-id']
    snapshot = page.request.get(f'{server.url}/v1/responses/{cursor}',
                                headers={'Authorization': f'Bearer {fx.token}'},
                                max_redirects=0, timeout=WAIT)
    assert snapshot.ok and snapshot.json()['status'] == 'failed', snapshot.status
    assert len(fx.requests) == 1 and not opened() and not fx.child_requests
    assert page.locator('article.job-notice').count() == 0


def notice(page, fx):
    notices = page.locator('article.job-notice')
    deadline = time.monotonic() + 10
    while not notices.count():
        fx.assert_clean()
        assert time.monotonic() < deadline, 'terminal notice did not appear in original chat'
        page.reload(wait_until='domcontentloaded', timeout=WAIT)
        # Wait for real transcript rehydration before checking the card again.
        assistant_text(page, fx.continue_answer)
        if not notices.count():
            page.wait_for_timeout(100)
    expect(notices).to_have_count(1)
    button = notices.get_by_role('button', name=re.compile(r'Queued job succeeded', re.I))
    expect(button).to_contain_text(CHILD_AGENT)
    if button.get_attribute('aria-expanded') == 'false':
        button.click()
    expect(button).to_have_attribute('aria-expanded', 'true')
    expect(notices).to_contain_text(fx.run_id)
    expect(notices).to_contain_text(fx.job_id)
    expect(notices).to_contain_text('wait_for_jobs')
    if fx.mode == 'current':
        expect(notices).not_to_contain_text(fx.child_value)
    durable_id = notices.get_attribute('data-durable-id') or notices.get_attribute('data-message-id')
    assert durable_id, 'notice lacks a durable key'
    return durable_id


def exercise(page, server, fx):
    connect(page, server, fx)
    with watch_effect(fx.child_path, opens=True) as opened:
        with page.expect_response(lambda r: r.request.method == 'POST' and
                                  urlsplit(r.url).path == '/chat/v1/responses') as begun:
            send(page, QUEUE_PROMPT)
        initial = begun.value
        assert initial.ok, initial.status
        if fx.mode == 'previous':
            prior(page, initial, server, fx, opened)
            return
        if fx.mode == 'current':
            for reader in (False, True):
                assert not fx.child_requests and not opened()
                approve_current(page, fx, reader=reader)

        fx.wait_held()
        assistant_text(page, 'Background worker queued. Exact run ID:')
        assert fx.queue_answer
        assistant_text(page, fx.queue_answer)
        assert fx.run_id and fx.job_id and len(fx.child_requests) == 1 and not opened()
        if fx.mode == 'go':
            # Read-only corroboration from the real mounted Go scheduler.
            # The current build intentionally does not expose a jobs endpoint here.
            response = page.request.get(f'{server.url}/v2/runs/{fx.run_id}',
                                        headers={'Authorization': f'Bearer {fx.token}'},
                                        max_redirects=0, timeout=WAIT)
            assert response.ok, response.status
            running = response.json()
            assert (running['id'], running['job_id'], running['status']) == (fx.run_id, fx.job_id, 'running')
        expect(page.locator('article.job-notice')).to_have_count(0)
        page.wait_for_url(CHAT)
        parent_url = page.url
        send(page, CONTINUE_PROMPT)
        assistant_text(page, fx.continue_answer)
        assert page.url == parent_url and len(fx.child_requests) == 1 and not opened()
        assert len(fx.parent_requests) == 3, 'unexpected foreground work before releasing worker'
        expect(page.locator('article.job-notice')).to_have_count(0)

        # A document disconnect and rehydration must not join or replay the
        # worker. The next provider round still waits on the original gate.
        page.reload(wait_until='domcontentloaded')
        assistant_text(page, fx.queue_answer)
        assistant_text(page, fx.continue_answer)
        assert len(fx.parent_requests) == 3 and len(fx.child_requests) == 1 and not opened()
        fx.release_child()
        first_id = notice(page, fx)
        assert opened() == [OPEN] and len(fx.child_requests) == 2, 'expected one exact read, then worker final'
        # Pinned Go may be finishing its automatic notification turn. Do
        # not let the manual exact wait be treated as a steering message.
        expect(page.locator('#sendBtn:not(.loading)')).to_be_visible()
        send(page, WAIT_PROMPT)
        assistant_text(page, f'Exact completed run {fx.run_id} returned:')
        assert fx.wait_answer
        assistant_text(page, fx.wait_answer)
        result = fx.wait_receipt
        assert result['run_id'] == fx.run_id and result['job_id'] == fx.job_id
        assert result['status'] == 'succeeded' and fx.child_value in result['response']
        assert len(fx.parent_requests) == 5 + fx.go_notice_posts
        assert fx.go_notice_posts == (1 if fx.mode == 'go' else 0)
        assert len(fx.child_requests) == 2 and not opened(), 'wait launched another read'
        count = len(fx.requests)
        page.reload(wait_until='domcontentloaded')
        assistant_text(page, fx.wait_answer)
        result_rows = page.locator('article.message.assistant').filter(has_text=fx.wait_answer)
        expect(result_rows).to_have_count(1)
        assert notice(page, fx) == first_id and page.url == parent_url
        assert len(fx.requests) == count and not opened(), 'reopen replayed provider work'
        fx.assert_clean()


def drive(binary, mode):
    with ParityFixture(mode) as fx:
        try:
            with fx.serve(binary) as server:
                # Isolate the Playwright driver too: the web agent fixture owns a short private
                # /tmp root even if the extracted checkout path is very long.
                with patch.dict(os.environ, fx.env, clear=True), sync_playwright() as playwright:
                    browser = playwright.chromium.launch(executable_path='/usr/bin/chromium',
                        headless=True, env=fx.env, args=[
                            '--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
                        ])
                    try:
                        context = browser.new_context(service_workers='block')
                        try:
                            restrict_browser(context, server.origin)
                            exercise(context.new_page(), server, fx)
                        finally:
                            context.close()
                    finally:
                        browser.close()
        except Exception:
            fx.assert_clean()
            raise
        if mode == 'previous':
            print('OK previous: same installed profile and queue call; detached tools absent and '
                  'forced call failed without worker inference, read or notice')
        else:
            details = ('startup read-only allowlist, no per-run consent; one upstream automatic notice turn'
                       if mode == 'go' else 'two one-time consents; display-only notice')
            print(f'OK {mode}: {details}; detached receipt, responsive parent, one real read, '
                  'one durable originating notice and exact wait result without replay')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    cli.add_argument('mode', choices=('go', 'previous', 'current'))
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        cli.error('provide an absolute executable path')
    drive(args.binary, args.mode)
