#!/usr/bin/env python3
"""A real Chromium delegation: three one-time decisions and two reloads.

The browser only drives published UI controls. Passive network observations,
loopback provider transcripts and inotify corroborate the visible behavior.
"""

import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import READ_ID, receipt, text_content
from web_delegation_fixture import (
    CHILD_AGENT, CHILD_ARGS, CHILD_MODEL, CHILD_READ_ID, CONTINUE_PROMPT,
    Fixture, PARENT_MODEL, SPAWN_ID, SPAWN_PROMPT,
)
from test_web_agent_browser import OPEN, WAIT, assistant_text, observed_posts, restrict_browser
from test_web_uploads_browser import attach, login, send


def capture(page, name, directory):
    if not directory:
        return
    stage = Path(__file__).resolve().parents[2]
    path = (Path(directory) / f'delegation-{name}.png').resolve()
    assert path.is_relative_to(stage), 'WEB_DELEGATION_SCREENSHOT_DIR must be inside stage'
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=path, timeout=WAIT)


def once(page, title):
    modal = page.get_by_role('dialog', name=title, exact=True)
    expect(modal).to_be_visible(timeout=WAIT)
    expect(modal.get_by_role('radio', name=re.compile('Allow once', re.I))).to_be_checked()
    expect(modal.get_by_role('radio')).to_have_count(1)
    return modal


def decide(page, modal, *, allow=True):
    def is_decision(response):
        return response.request.method == 'POST' and response.url.endswith('/approval')

    with page.expect_response(is_decision) as decision:
        modal.get_by_role('button', name='Approve' if allow else 'Deny', exact=True).click()
    reply = decision.value
    assert reply.ok and reply.json()['outcome'] == ('accepted' if allow else 'denied'), reply.status
    payload = reply.request.post_data_json
    assert payload['choice'] == (0 if allow else 1) and payload['resume_auto'] is False
    expect(modal).to_be_hidden(timeout=WAIT)
    assert payload['response_id'] and payload['approval_id']
    return reply.url, payload['response_id'], payload['approval_id']


def spawn_card(page):
    """Open the stock transcript's group, if present, and the actual tool card."""
    card = page.locator('article.message.tool').filter(
        has=page.locator('.tool-name').filter(has_text=re.compile(r'^spawn_agent$')),
    )
    toggle = card.locator('button.tool-toggle')
    group = page.locator('button.tool-group-toggle').filter(has_text='spawn_agent')
    expect(toggle.or_(group).first).to_be_visible(timeout=WAIT)
    if group.is_visible() and group.get_attribute('aria-expanded') == 'false':
        group.click()
    expect(card).to_have_count(1)
    if toggle.get_attribute('aria-expanded') != 'true':
        toggle.click()
    return card


def assert_live(page, fx, label):
    card = spawn_card(page)
    expect(card.locator('.tool-summary')).to_have_text(label)
    status = card.locator('.tool-status')
    expect(status).to_have_attribute('aria-label', 'Running')
    progress = card.locator('.tool-progress')
    expect(progress).to_contain_text('Thinking')
    expect(progress).to_contain_text(CHILD_AGENT)
    assert fx.posts == 3, 'reload launched a second child or resumed the parent early'


def assert_history(page, label, child_answer):
    # The terminal refresh replaces the live cards with the saved group.
    # Wait for that group before expanding, not a disappearing live row.
    group = page.locator('button.tool-group-toggle').filter(has_text='spawn_agent')
    expect(group).to_be_visible(timeout=WAIT)
    card = spawn_card(page)
    expect(card.locator('.tool-summary')).to_have_text(label)
    expect(card.locator('.tool-status')).to_have_attribute('aria-label', 'Complete')
    progress = card.locator('.tool-progress')
    expect(progress).to_contain_text('1 tool call')
    expect(progress).not_to_contain_text(re.compile(r'Thinking|Reading files|1 active|detached'))
    expect(card.get_by_role('button', name=re.compile(r'^Open subagent:'))).to_have_count(0)
    # Scope this to the expanded spawn card. The parent may repeat evidence
    # in its own answer, but ToolDetails must not render two child results.
    expect(card.locator('button.tool-toggle')).to_have_attribute('aria-expanded', 'true')
    output = card.locator('.subagent-result')
    expect(output).to_be_visible()
    expect(output).to_have_text(child_answer)
    assert card.inner_text().count(child_answer) == 1, 'duplicate child output in expanded spawn card'


def provider_evidence(fx):
    requests = fx.requests
    assert [item['model'] for item in requests] == [
        PARENT_MODEL, PARENT_MODEL, CHILD_MODEL, CHILD_MODEL, PARENT_MODEL, PARENT_MODEL,
    ], 'wrong provider/worker order or duplicate work'
    parent_read, parent_spawn, child_initial, child_followup, parent_final, continued = requests
    assert fx.read_value in receipt(parent_spawn['messages'], READ_ID, 'read_file',
                                    {'path': fx.read_path.name})
    assert fx.child_value in receipt(child_followup['messages'], CHILD_READ_ID, 'read_file', CHILD_ARGS)
    result = json.loads(receipt(parent_final['messages'], SPAWN_ID, 'spawn_agent', fx.spawn_args))
    assert result['status'] == 'completed' and result['agent_name'] == CHILD_AGENT
    assert result['output'] == fx.child_answer and fx.child_value in result['output'], (
        'actual child answer did not reach parent')
    assert fx.child_value not in json.dumps([parent_read, parent_spawn, child_initial]), (
        'withheld bytes reached a model before the child read')
    assert fx.attachment_value in json.dumps(parent_read, ensure_ascii=False), (
        'parent did not receive the uploaded attachment')
    child_wire = json.dumps([child_initial, child_followup], ensure_ascii=False)
    for attachment in (fx.attachment_value, str(fx.attachment_path), fx.attachment_path.name):
        assert attachment not in child_wire, 'child inherited an unassigned attachment'
    assert any(m['role'] == 'assistant' and fx.spawn_answer in text_content(m)
               for m in continued['messages']), 'continued turn lost the parent answer'


def journey(page, server, fx, screenshots):
    page.set_default_timeout(WAIT)
    requests = []
    page.on('request', lambda request: requests.append(request))
    login(page, server, fx)
    label = 'Verify the scoped evidence'
    fx.spawn_args['label'] = label
    with watch_effect(fx.read_path, opens=True) as parent_opens, \
            watch_effect(fx.child_path, opens=True) as child_opens:
        attach(page, [fx.attachment_path])
        assert fx.posts == 0 and not parent_opens() and not child_opens()
        send(page, SPAWN_PROMPT)
        parent = once(page, 'Allow repository inspection?')
        expect(parent.get_by_role('region', name='Request details')).to_contain_text(str(fx.read_path))
        page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
        chat_url = page.url
        assert fx.posts == 1 and not parent_opens() and not child_opens()
        assert not observed_posts(requests, '/approval')
        parent_decision = decide(page, parent)

        launch = once(page, f'Allow child worker {CHILD_AGENT} to run?')
        details = launch.get_by_role('region', name='Request details')
        for disclosed in (CHILD_AGENT, CHILD_MODEL, str(fx.workspace), fx.spawn_args['prompt']):
            expect(details).to_contain_text(disclosed)
        assert fx.posts == 2 and not child_opens(), 'worker ran without an explicit launch decision'
        assert parent_opens() == [OPEN], 'parent read was not executed exactly once'
        assert len(observed_posts(requests, '/approval')) == 1
        capture(page, 'launch-approval', screenshots)
        launch_decision = decide(page, launch)

        # The actual child request is held at the synthetic peer. Frontend's
        # generic "Delegating work" fallback alone is not live child evidence.
        fx.wait_posts(3)
        fx.assert_child_connected()
        assert fx.requests[-1]['model'] == CHILD_MODEL
        assert_live(page, fx, label)
        capture(page, 'child-live', screenshots)
        assert not child_opens()
        page.reload(wait_until='domcontentloaded')
        assert page.url == chat_url
        assert_live(page, fx, label)
        fx.assert_child_connected()
        assert len(observed_posts(requests, '/v1/responses')) == 1 and not child_opens()
        capture(page, 'child-live-reloaded', screenshots)

        fx.release_child()
        read = once(page, f'Allow {CHILD_AGENT} to inspect the repository?')
        expect(read.get_by_role('region', name='Request details')).to_contain_text(str(fx.child_path))
        expect(page.locator('article.message.tool .tool-progress').filter(has_text=CHILD_AGENT)) \
            .to_contain_text('Reading files · 1 tool call · 1 active')
        assert fx.posts == 3 and not child_opens(), 'child read bypassed user consent'
        assert len(observed_posts(requests, '/approval')) == 2
        capture(page, 'child-read-approval', screenshots)
        child_decision = decide(page, read)
        decisions = [parent_decision, launch_decision, child_decision]
        assert len({item[:2] for item in decisions}) == 1, 'decisions were not on the same parent run'
        assert len({item[2] for item in decisions}) == 3, 'one-time prompts reused a decision identity'

        assistant_text(page, fx.spawn_answer)
        assert child_opens() == [OPEN] and not parent_opens(), 'exactly one approved child read required'
        assert fx.posts == 5 and page.url == chat_url
        assert_history(page, label, fx.child_answer)

        page.reload(wait_until='domcontentloaded')
        assistant_text(page, fx.spawn_answer)
        assert_history(page, label, fx.child_answer)
        attached = page.locator('article.message.user').filter(has_text=SPAWN_PROMPT)
        expect(attached.locator('.message-file').filter(has_text=fx.attachment_path.name)).to_be_visible()
        assert page.url == chat_url
        assert fx.posts == 5 and not child_opens() and not parent_opens(), 'reload reran work'
        assert len(observed_posts(requests, '/v1/responses')) == 1, 'reload sent a new prompt'
        capture(page, 'history-reloaded', screenshots)
        send(page, CONTINUE_PROMPT)
        assistant_text(page, fx.continue_answer)
        assert page.url == chat_url and not child_opens() and not parent_opens()
        assert_history(page, label, fx.child_answer)
        capture(page, 'continued', screenshots)

    upload, = observed_posts(requests, '/uploads')
    assert upload.response() and upload.response().status == 201
    assert len(observed_posts(requests, '/approval')) == 3
    assert len(observed_posts(requests, '/v1/responses')) == 2
    assert not observed_posts(requests, '/cancel')
    provider_evidence(fx)
    fx.assert_clean()


def stop_or_deny(page, server, fx):
    page.set_default_timeout(WAIT)
    login(page, server, fx)
    with watch_effect(fx.child_path, opens=True) as hits:
        send(page, SPAWN_PROMPT)
        launch = once(page, f'Allow child worker {CHILD_AGENT} to run?')
        assert fx.posts == 1 and not hits()
        cancel = fx.scenario == 'cancel'
        _, rid, _ = decide(page, launch, allow=cancel)
        if cancel:
            fx.assert_child_connected()
            live_child = spawn_card(page).locator('.tool-progress').filter(has_text=CHILD_AGENT)
            expect(live_child).to_contain_text('Thinking')
            with page.expect_response(lambda r: r.request.method == 'POST' and
                                      r.url.endswith(f'/v1/responses/{rid}/cancel')) as stopped:
                page.get_by_role('button', name='Stop', exact=True).click()
            assert stopped.value.ok
            fx.assert_child_disconnected()
            expect(page.locator('#sendBtn:not(.loading)')).to_be_visible()
            assert [r['model'] for r in fx.requests] == [PARENT_MODEL, CHILD_MODEL]
        else:
            assistant_text(page, fx.spawn_answer)
            assert [r['model'] for r in fx.requests] == [PARENT_MODEL, PARENT_MODEL]
            result = receipt(fx.requests[-1]['messages'], SPAWN_ID, 'spawn_agent', fx.spawn_args)
            assert json.loads(result)['status'] == 'denied'
        assert not hits() and fx.child_value not in json.dumps(fx.requests)


def run(executable, scenario):
    screenshots = os.environ.get('WEB_DELEGATION_SCREENSHOT_DIR')
    # Inherits the short private /tmp root and disposable home/repo/provider
    # from tests/support/web_agent_fixture.py, including the isolated Chromium profile root.
    success = scenario == 'success'
    with Fixture(hold_child=True, attachment=success, parent_read=success, scenario=scenario) as fx, \
            fx.serve(executable) as server:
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
                    if success:
                        journey(context.new_page(), server, fx, screenshots)
                    else:
                        stop_or_deny(context.new_page(), server, fx)
                finally:
                    context.close()
            finally:
                browser.close()


def main(executable):
    for scenario in ('success', 'deny_spawn', 'cancel'):
        run(executable, scenario)
    print('OK: Chromium approved a real named worker and its scoped read, reloaded live '
          'and historical activity without duplication, continued the parent session, denied a launch and stopped an active worker')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: test_web_delegation_browser.py /absolute/path/to/term-llm')
    main(sys.argv[1])
