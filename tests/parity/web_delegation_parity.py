#!/usr/bin/env python3
"""Real Chromium differential: web_delegation_parity.py ABS_BINARY go|previous|current.

The same installed parent task, repository reads and named child run against a
local streaming Chat Completions peer. Go uses a session-scoped workspace grant;
the current build authorizes each operation once. The previous build runs the same parent read but cannot
execute the same spawn call. The fixture checks actual function result pairs.
"""

import argparse
import os
from pathlib import Path
import re
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_delegation_fixture import CHILD_MODEL, CONTINUE_PROMPT, PARENT_MODEL, SPAWN_PROMPT, Fixture
from test_web_agent_browser import assistant_text, restrict_browser, send


WAIT = 7000
OPEN = 0x20


def approval(page):
    return page.get_by_role('dialog').filter(has=page.locator('.approval-request'))


def approve(page, mode, target, *, workspace=False):
    modal = approval(page)
    expect(modal).to_be_visible(timeout=WAIT)
    details = modal.get_by_role('region', name='Request details')
    expect(details).to_contain_text(str(target), timeout=WAIT)
    if workspace:
        expect(modal.get_by_role('heading', name='Allow workspace access?')).to_be_visible()
        choice = modal.get_by_role('radio', name=re.compile(r'^Allow this session\b'))
        choice.check()
    else:
        choice = modal.get_by_role('radio', name=re.compile(r'^Allow once\b', re.I))
        expect(modal.get_by_role('radio')).to_have_count(1)
        expect(choice).to_be_checked()

    with page.expect_response(lambda r: r.request.method == 'POST' and
                              urlsplit(r.url).path.endswith('/approval')) as decision:
        modal.get_by_role('button', name='Approve', exact=True).click()
    response = decision.value
    assert response.ok and response.json().get('outcome') == 'accepted', response.status
    body = response.request.post_data_json
    assert body['approval_id'] and body['response_id'], 'decision missing live approval identity'
    if mode != 'go':
        assert body['choice'] == 0 and body.get('resume_auto') is False, 'not a one-time decision'
    else:
        assert workspace and body['choice'] == 1, 'Go decision was not session-only'


def exercise(page, server, fx, mode):
    page.set_default_timeout(WAIT)
    page.goto(server.url + '/', wait_until='domcontentloaded')
    expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible()
    page.get_by_label('Server token').fill(fx.token)
    page.get_by_role('button', name='Connect to server').click()
    expect(page.locator('.new-chat-agent-pinned .new-chat-project-value')).to_have_text(fx.agent)
    assert not fx.requests, 'opening the draft contacted the provider'

    with watch_effect(fx.read_path, opens=True) as parent_opens, watch_effect(fx.child_path, opens=True) as child_opens:
        with page.expect_response(lambda r: r.request.method == 'POST' and
                                  urlsplit(r.url).path == '/chat/v1/responses') as started:
            send(page, SPAWN_PROMPT)
        initial = started.value
        assert initial.ok, initial.status
        expect(approval(page)).to_be_visible(timeout=WAIT)
        assert len(fx.requests) == 1 and not parent_opens() and not child_opens()
        approve(page, mode, fx.workspace if mode == 'go' else fx.read_path.name,
                workspace=mode == 'go')
        fx.wait_posts(2, timeout=6)
        assert parent_opens() == [OPEN] and not child_opens(), 'parent read opened the wrong file'

        if mode == 'previous':
            expect(page.locator('#sendBtn:not(.loading)')).to_be_visible(timeout=WAIT)
            cursor = initial.headers['x-response-id']
            snapshot = page.request.get(f'{server.url}/v1/responses/{cursor}',
                                        headers={'Authorization': f'Bearer {fx.token}'},
                                        max_redirects=0, timeout=WAIT)
            assert snapshot.ok and snapshot.json()['status'] == 'failed', snapshot.status
            assert [r['model'] for r in fx.requests] == [PARENT_MODEL, PARENT_MODEL]
            assert not child_opens(), 'previous executable opened the child file'
            assert not page.get_by_text(fx.spawn_answer, exact=True).count()
            print('previous: same named parent and approved read; rejected the spawn call, no child POST or read')
            return

        if mode == 'current':
            expect(approval(page)).to_be_visible()
            assert len(fx.requests) == 2 and not child_opens(), 'child started before spawn approval'
            approve(page, mode, fx.spawn_args['agent_name'])
        fx.wait_posts(3, timeout=6)
        fx.assert_child_connected(timeout=5)
        assert not child_opens(), 'child file opened before the child requested it'
        assert [r['model'] for r in fx.requests] == [PARENT_MODEL, PARENT_MODEL, CHILD_MODEL]
        fx.release_child()
        if mode == 'current':
            expect(approval(page)).to_be_visible()
            assert len(fx.requests) == 3 and not child_opens(), 'child read advanced before approval'
            approve(page, mode, fx.child_path.name)
        assistant_text(page, fx.spawn_answer)
        assert child_opens() == [OPEN], 'child did not open its own target exactly once'
        assert [r['model'] for r in fx.requests] == [PARENT_MODEL, PARENT_MODEL, CHILD_MODEL,
                                                    CHILD_MODEL, PARENT_MODEL]

        page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
        parent_url = page.url
        page.reload(wait_until='domcontentloaded')
        assistant_text(page, fx.spawn_answer)
        assert len(fx.requests) == 5, 'reload launched provider work'
        send(page, CONTINUE_PROMPT)
        assistant_text(page, fx.continue_answer)
        assert page.url == parent_url, 'continuation changed the active parent session'
        assert [r['model'] for r in fx.requests[5:]] == [PARENT_MODEL]
        assert not parent_opens() and not child_opens(), 'continuation re-read a fixture file'

    approvals = ('session workspace grant, no separate delegation/read approval'
                 if mode == 'go' else 'three one-time approvals')
    print(f'{mode}: {approvals}; real named child read, matched parent receipt, visible result and same-session continuation')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('provide an absolute executable path')
    with Fixture(prior=args.mode == 'previous', hold_child=args.mode != 'previous', attachment=False) as fx:
        with fx.serve(args.binary, go=args.mode == 'go') as server:
            # Playwright's driver creates the profile, so isolate its temp and
            # home too. The web agent fixture constructs the required short private /tmp root.
            with patch.dict(os.environ, fx.env, clear=True), sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path='/usr/bin/chromium', headless=True, env=fx.env,
                    args=['--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                          '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
                )
                try:
                    context = browser.new_context(service_workers='block')
                    try:
                        restrict_browser(context, server.origin)
                        exercise(context.new_page(), server, fx, args.mode)
                    finally:
                        context.close()
                finally:
                    browser.close()


if __name__ == '__main__':
    main()
