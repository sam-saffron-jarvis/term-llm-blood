#!/usr/bin/env python3
"""Prove detached job history and exact readback survive real web process restarts."""

from contextlib import ExitStack, closing, contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import time
from unittest.mock import patch
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import text_content
from web_agent_parity import http, json_ok
from queue_agent_fixture import CHILD_AGENT, QUEUE_PROMPT, WAIT_PROMPT, Fixture
from test_web_agent_browser import OPEN, WAIT, assistant_text, observed_posts, restrict_browser
from test_web_uploads_browser import login, send
from test_web_delegation_browser import decide
from test_named_agent_lifecycle import PR_SET_CHILD_SUBREAPER, Process, children, reap_orphans
from test_queue_agent_browser import scope_once, terminal_notice


def native_run(fx):
    """Read, but never mutate, this fixture's private native scheduler store."""
    data = Path(fx.env['XDG_DATA_HOME']) / 'term-llm-blood'
    db, = data.glob('web-jobs-*.sqlite3')
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        conn.row_factory = sqlite3.Row
        job, = conn.execute('SELECT id, runner_type FROM jobs_v2')
        run, = conn.execute('SELECT * FROM job_runs_v2')
        kinds = [kind for ident, kind in conn.execute(
            'SELECT run_id, event_type FROM job_run_events_v2 ORDER BY id') if ident == fx.run_id]
        journal = [tuple(row) for row in conn.execute(
            'SELECT owner_session, owner_agent, run_id, status, delivery FROM b7b_notice_journal')]
    assert dict(job) == {'id': fx.job_id, 'runner_type': 'llm'}
    assert (run['id'], run['job_id'], run['attempt']) == (fx.run_id, fx.job_id, 1)
    assert kinds.count('queued') == kinds.count('running') == 1, kinds
    return dict(run), kinds, journal


def history(server, fx, selector):
    route = ('/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1'
             f'&selected_session={quote(selector, safe="")}')
    with http(server, fx, 'GET', route) as response:
        state = json_ok(response)
    assert state['selected_session']['agent'] == fx.agent
    return state['selected_session']['id'], state['selected_transcript']['bodies']['messages']


def notices(messages):
    # An accidental assistant/text encoding must not pass as a job notice.
    result = []
    for msg in messages:
        parts = [p for p in msg.get('parts', []) if p['type'] == 'job_notification']
        if parts or msg['role'] == 'job-notice':
            assert msg['role'] == 'job-notice' and len(parts) == 1, 'incorrect notice wire role/part'
            result.append((msg['id'], parts[0]))
    return result


def terminal(server, fx, selector, sid, *, interrupted):
    expected = 'failed' if interrupted else 'succeeded'
    until = time.monotonic() + 7
    while True:
        fx.assert_clean()
        selected, messages = history(server, fx, selector)
        assert selected == sid, 'history moved to a different web session'
        found = notices(messages)
        assert len(found) <= 1, 'duplicate terminal notice'
        if found:
            break
        assert time.monotonic() < until, 'no terminal notice delivered to the original session'
        time.sleep(.05)
    (ident, part), = found
    notice = part['job_notification']
    assert ident and part['text'], 'notice has no stable ID or honest terminal text'
    assert {key: notice[key] for key in ('job_id', 'run_id', 'agent', 'status', 'delivery')} == {
        'job_id': fx.job_id, 'run_id': fx.run_id, 'agent': CHILD_AGENT, 'status': expected,
        'delivery': 'published',
    }
    answer, kinds, journal = native_run(fx)
    assert journal == [(sid, fx.agent, fx.run_id, expected, 'published')], journal
    assert answer['status'] == expected and answer['finished_at']
    assert kinds[-1] == expected and kinds.count(expected) == 1, kinds
    if interrupted:
        assert answer['exit_reason'] == 'worker_lost'
        assert 'interrupt' in (answer['error'] or '').lower()
        assert re.search(r'interrupt|unknown', part['text'], re.I), 'notice hides interruption'
        assert not answer['response'] and fx.child_value not in json.dumps(messages)
    else:
        assert answer['response'] == fx.child_answer, 'native run lost the worker result'
    return ident, part


@contextmanager
def browser_page(browser, server):
    context = browser.new_context(service_workers='block')
    try:
        restrict_browser(context, server.origin)
        page = context.new_page()
        page.set_default_timeout(WAIT)
        yield page
    finally:
        context.close()


def queue(page, fx):
    send(page, QUEUE_PROMPT)
    launch = scope_once(page, fx)
    assert not fx.child_requests, 'work started before one-time launch consent'
    launch_url, launch_rid, launch_aid = decide(page, launch)
    scope = scope_once(page, fx, scope=True)
    assert not fx.child_requests, 'work started before workspace scope consent'
    url, rid, aid = decide(page, scope)
    assert (launch_url, launch_rid) == (url, rid) and launch_aid != aid
    page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
    fx.wait_held()
    assistant_text(page, 'Background worker queued. Exact run ID:')
    assert fx.queue_answer
    assistant_text(page, fx.queue_answer)
    assert fx.job_id and fx.run_id and fx.run_id in fx.queue_answer
    assert len(fx.child_requests) == 2, 'worker did not reach the held, real file-read follow-up'
    return urlsplit(page.url).path


def render_notice(page, fx, *, interrupted):
    card = terminal_notice(page, fx, status='failed' if interrupted else 'succeeded')
    if interrupted:
        expect(card).to_contain_text(re.compile(r'interrupt|unknown', re.I))
    ident = card.get_attribute('data-message-id')
    assert ident, 'rendered notice has no stable message ID'
    return ident


def crash_owner(server, fx, scheduler):
    """Freeze only the owned scheduler, then crash it so startup must recover the run."""
    with ExitStack() as stack:
        [actor_pid] = children(scheduler.pid)
        actor = Process(actor_pid, stack)
        stack.callback(actor.cleanup)
        scheduler.pause()
        server.process.kill()
        assert server.process.wait(timeout=3) == -signal.SIGKILL
        scheduler.send(signal.SIGKILL)
        scheduler.wait_for_exit('web scheduler crash')
        actor.wait_for_exit('worker crash')
        fx.wait_disconnected()


def journey(binary, fx, browser, *, interrupted):
    with ExitStack() as owned, watch_effect(fx.child_path, opens=True) as hits:
        with fx.serve(binary) as server:
            with browser_page(browser, server) as page:
                login(page, server, fx)
                path = queue(page, fx)
                selector = path.rsplit('/', 1)[-1]
                sid, messages = history(server, fx, selector)
                assert not notices(messages), 'unfinished worker was reported terminal'
                held, _, journal = native_run(fx)
                assert held['status'] == 'running' and not held['finished_at'] and not journal
                [scheduler_pid] = children(server.process.pid)
                scheduler = Process(scheduler_pid, owned)
                owned.callback(scheduler.cleanup)
                assert hits() == [OPEN], 'worker did not open the approved file exactly once'
                assert len(fx.parent_requests) == 2, 'queue receipt required an extra parent invocation'
                if not interrupted:
                    fx.release_child()
                    before = terminal(server, fx, selector, sid, interrupted=False)
                    page.reload(wait_until='domcontentloaded')
                    before_card = render_notice(page, fx, interrupted=False)
                    assert len(fx.parent_requests) == 2, 'notice started a provider turn'
            # The browser and its streams are gone before either server is stopped.
            if interrupted:
                crash_owner(server, fx, scheduler)
                orphan, _, journal = native_run(fx)
                assert orphan['status'] == 'running' and not journal, 'crash did not leave an unreconciled run'
                fx.release_child()
        scheduler.wait_for_exit('web owner shutdown')

        with fx.serve(binary) as restarted, browser_page(browser, restarted) as page:
            # Login directly to the existing session, not a new-chat draft.
            requests = []
            page.on('request', lambda request: requests.append(request))
            page.goto(restarted.origin + path, wait_until='domcontentloaded')
            expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible()
            page.get_by_label('Server token').fill(fx.token)
            page.get_by_role('button', name='Connect to server').click()
            assistant_text(page, fx.queue_answer)
            before_wait = terminal(restarted, fx, selector, sid, interrupted=interrupted)
            if not interrupted:
                assert before_wait == before, 'delivered notice changed across restart'
            status = 'failed' if interrupted else 'succeeded'
            page.reload(wait_until='domcontentloaded')
            assistant_text(page, fx.queue_answer)
            card_id = render_notice(page, fx, interrupted=interrupted)
            if not interrupted:
                assert card_id == before_card, 'rendered notice identity changed across restart'
            assert not observed_posts(requests, '/v1/responses'), 'reopen submitted a new prompt'
            assert len(fx.parent_requests) == len(fx.child_requests) == 2, 'restart replayed work'
            assert not hits(), 'restart read/wrote evidence again'

            send(page, WAIT_PROMPT)
            wait_heading = f'Exact run {fx.run_id} ended' if interrupted else f'Exact completed run {fx.run_id}'
            assistant_text(page, wait_heading)
            receipt = fx.wait_receipt
            assert (receipt['job_id'], receipt['run_id'], receipt['status']) == (fx.job_id, fx.run_id, status)
            if interrupted:
                assert receipt['exit_reason'] == 'worker_lost' and not receipt.get('response')
                assert fx.child_value not in json.dumps(receipt), 'interrupted result invented a completion'
            else:
                assert receipt['response'] == fx.child_answer, 'wait did not return the full original result'
            notice_lines = before_wait[1]['text'].splitlines()
            for request in fx.parent_requests[-2:]:
                for message in request['messages']:
                    assert message['role'] != 'job-notice' and not any(
                        line in text_content(message) for line in notice_lines if line.strip()
                    ), 'notice text was fed back as provider instructions'
            assert len(observed_posts(requests, '/v1/responses')) == 1
            assert len(fx.parent_requests) == 4 and len(fx.child_requests) == 2

            _, committed = history(restarted, fx, selector)
            page.reload(wait_until='domcontentloaded')
            assistant_text(page, wait_heading)
            assert render_notice(page, fx, interrupted=interrupted) == card_id
            answers = page.locator('article.message.assistant > .message-body > .markdown-body')
            expect(answers.filter(has_text=wait_heading)).to_have_count(1)
            # Cross multiple native scheduler polls, with both the provider and
            # browser open, to catch late redispatch or duplicate publication.
            until = time.monotonic() + 1.15
            while time.monotonic() < until:
                selected, current = history(restarted, fx, selector)
                assert selected == sid and current == committed, 'reload replayed or modified the transcript'
                assert notices(current) == [before_wait]
                assert len(fx.parent_requests) == 4 and len(fx.child_requests) == 2
                assert not hits(), 'queued work or wait replay repeated the file effect'
                time.sleep(.08)
            assert terminal(restarted, fx, selector, sid, interrupted=interrupted) == before_wait
            assert len(observed_posts(requests, '/v1/responses')) == 1
            assert not observed_posts(requests, '/approval'), 'reopen or wait requested another grant'
            fx.assert_clean()

        # Reopen a second time after the exact wait and its final answer
        # have committed. Merely selecting history cannot rerun the lookup.
        with fx.serve(binary) as final:
            assert history(final, fx, selector) == (sid, committed)
            assert terminal(final, fx, selector, sid, interrupted=interrupted) == before_wait
            assert len(fx.parent_requests) == 4 and len(fx.child_requests) == 2
            assert not hits()
            fx.assert_clean()


def exercise(binary, *, interrupted):
    # Fixture inherits the web agent fixture's short private /tmp root, including browser temp files.
    scenario = 'interrupted' if interrupted else 'success'
    with Fixture(hold_child='after_read', scenario=scenario) as fx, \
            patch.dict(os.environ, fx.env, clear=True), sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path='/usr/bin/chromium', headless=True, env=fx.env, timeout=WAIT,
            args=['--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
        )
        try:
            journey(binary, fx, browser, interrupted=interrupted)
        finally:
            browser.close()


def deadline_expired(*_):
    raise AssertionError('queue agent restart exceeded its fixture time bound')


def main(binary):
    # The test process alone adopts its orphaned, disposable fixture descendants.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), 'could not adopt fixture descendants')
    signal.signal(signal.SIGALRM, deadline_expired)
    signal.alarm(78)
    try:
        exercise(binary, interrupted=False)
        exercise(binary, interrupted=True)
    finally:
        signal.alarm(0)
        reap_orphans()
    print('OK: detached result and durable notice survived restart; interrupted work was not replayed')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit('usage: test_queue_agent_restart.py /absolute/path/to/term-llm')
    main(sys.argv[1])
