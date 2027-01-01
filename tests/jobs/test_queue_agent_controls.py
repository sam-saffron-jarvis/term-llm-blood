#!/usr/bin/env python3
"""Detached installed-agent controls against the real web executable.

No synthetic job endpoints: the local peer sees only Chat Completions. Watch
workspace effects, real paired tool results, and both chats' saved transcripts.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import sys
import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import last_user, receipt, tool_call, tool_names
from queue_agent_fixture import (CHILD_AGENT, CHILD_MODEL, Fixture, OTHER_PROMPT, PARENT_MODEL,
                         QUEUE_PROMPT, WAIT_PROMPT)
from test_web_agent_browser import assistant_text, restrict_browser
from test_web_agent_controls import PROMPT, events, finish, json_request, request, text_of, until_prompt
from test_web_delegation_controls import assert_idle, consent

OPEN = 0x20
NOTICE = 'job-notice'
END = 'response.tool_exec.end'


class Controls(Fixture):
    """Pass edge-case arguments through actual advertised provider tools."""

    probe_args = None
    probe_output = None
    probe_prompt = None
    probe_id = None
    probe_tool = None
    probe_text = 'Requested tool result inspected.'

    def reply(self, body, index):
        if last_user(body) != self.probe_prompt:
            return super().reply(body, index)
        assert body['model'] == PARENT_MODEL and self.probe_tool in tool_names(body)
        paired = (self.probe_id, self.probe_tool, self.probe_args)
        messages = body['messages']
        if not any(m.get('tool_call_id') == paired[0] for m in messages):
            return tool_call(*paired)
        self.probe_output = receipt(messages, *paired)
        return self.probe_text

    def probe(self, server, tool, args, *, sid='', success=False):
        self.probe_id = 'control-' + secrets.token_hex(8)
        self.probe_prompt = 'Inspect one tool operation: ' + self.probe_id
        self.probe_tool, self.probe_args, self.probe_output = tool, args, None
        sid, text, result = plain_turn(server, self, self.probe_prompt, sid=sid)
        assert text == self.probe_text and self.probe_output, 'missing paired result for ' + tool
        [end] = [e for e in result if e['type'] == END and e['tool_name'] == tool]
        assert end['success'] is success, end
        return sid, self.probe_output


@contextmanager
def turn(server, fx, text, *, sid=''):
    client = 'controls-' + secrets.token_hex(10)
    payload = {'stream': True, 'include_server_tools': True, 'no_project': True,
               'agent': fx.agent, 'client_message_id': client, 'input': [
                   {'type': 'message', 'role': 'user', 'content': text, 'client_message_id': client}]}
    with request(server, 'POST', '/v1/responses', token=fx.token, sid=sid, payload=payload) as (_, response):
        stream = events(response)
        first = next(stream)
        assert first['type'] == 'response.created', first
        actual_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
        assert actual_sid and rid and (not sid or actual_sid == sid)
        yield actual_sid, rid, stream


def plain_turn(server, fx, text, *, sid=''):
    with turn(server, fx, text, sid=sid) as (sid, rid, stream):
        result = finish(stream, 'response.completed')
        assert all(e['type'] != PROMPT for e in result), result
    assert_idle(server, sid, rid, 'completed')
    return sid, text_of(result), result


def snapshot(server, sid):
    path = f'/v1/sessions?selected_only=1&include_transcript=1&selected_session={sid}'
    body = json_request(server, 'GET', path, sid=sid, token=server.token)
    assert body['selected_session']['id'] == sid
    return body['selected_session']['number'], body['selected_transcript']['bodies']['messages']


def notices(messages):
    return [message for message in messages if message['role'] == NOTICE]


def wait_notice(server, sid, fx, status):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        number, messages = snapshot(server, sid)
        seen = notices(messages)
        if seen:
            [message] = seen
            [part] = [p for p in message['parts'] if p['type'] == 'job_notification']
            payload = part['job_notification']
            assert payload['run_id'] == fx.run_id and payload['job_id'] == fx.job_id, payload
            assert payload['status'] == status and payload['agent'] == CHILD_AGENT, payload
            assert part['text'].strip() and fx.child_value not in json.dumps(message)
            return number, message
        time.sleep(0.05)
    raise AssertionError('subscribed terminal run produced no durable notice')


def no_notice(server, sid):
    number, messages = snapshot(server, sid)
    assert not notices(messages), 'unexpected completion notice in unsubscribed or unrelated chat'
    return number


def is_child_empty(fx, opened):
    assert not fx.child_requests and not opened(), 'worker provider/read happened before both consents'


def queue(server, fx, opened, *, deny=None):
    # Denial may occur at either step; even a previously approved launch does
    # not let the background reader dispatch before a separate scope decision.
    with turn(server, fx, QUEUE_PROMPT) as (sid, rid, stream):
        launch = until_prompt(stream)
        assert launch['operation'] == 'queue_agent' and launch['agent'] == CHILD_AGENT, launch
        assert fx.posts == 1
        is_child_empty(fx, opened)
        consent(server, sid, rid, launch, allow=deny != 'launch')
        prompts = [(launch, deny != 'launch')]
        if deny != 'launch':
            scope = until_prompt(stream)
            assert scope['operation'] == 'queue_agent_read' and scope['agent'] == CHILD_AGENT, scope
            assert scope['approval_id'] != launch['approval_id'], scope
            disclosure = ' '.join(scope.get(key, '') for key in ('body', 'path', 'work_dir'))
            for disclosed in (str(fx.workspace), 'read_file only', CHILD_MODEL, fx.queue_args['prompt']):
                assert disclosed in disclosure, scope
            assert fx.posts == 1
            is_child_empty(fx, opened)
            consent(server, sid, rid, launch, allow=True, repeat=True)
            is_child_empty(fx, opened)
            consent(server, sid, rid, scope, allow=deny != 'scope')
            prompts.append((scope, deny != 'scope'))
        result = finish(stream, 'response.completed')
        assert all(e['type'] != PROMPT for e in result), result
    assert_idle(server, sid, rid, 'completed')
    for prompt, allowed in prompts:
        consent(server, sid, rid, prompt, allow=allowed, repeat=True)
    [end] = [e for e in result if e['type'] == END and e['tool_name'] == 'queue_agent']
    assert end['success'] is (deny is None), end
    if deny is None:
        assert re.fullmatch(r'run_[0-9a-f]{24}', fx.run_id), 'receipt did not identify an actual run'
        assert fx.run_id in text_of(result) and text_of(result) == fx.queue_answer
    else:
        assert text_of(result) and not fx.run_id
    return sid, text_of(result)


def assert_counts(fx, parent, child):
    assert (len(fx.parent_requests), len(fx.child_requests), fx.posts) == (parent, child, parent + child)
    fx.assert_clean()


def unavailable(server, fx, sid, run_id):
    _, output = fx.probe(server, 'wait_for_jobs', {'run_ids': [run_id], 'poll_interval_seconds': 1}, sid=sid)
    [row] = json.loads(output)
    assert row['run_id'] == run_id and row['status'] == 'not_found' and row['error'], row
    assert not row.get('response') and fx.child_value not in json.dumps(row)
    return row['error']


def excessive_batch(server, fx, sid, run_id):
    # Nine distinct syntactically valid IDs; include the actual run so silently
    # truncating or processing valid entries first cannot pass this control.
    unknown = [run_id[:-8] + f'{i:08x}' for i in range(9)]
    ids = [run_id] + [item for item in unknown if item != run_id][:8]
    assert len(ids) == len(set(ids)) == 9
    _, output = fx.probe(server, 'wait_for_jobs', {'run_ids': ids, 'poll_interval_seconds': 1}, sid=sid)
    assert json.loads(output)['error']['code'] == 'invalid_params', output
    assert fx.child_value not in output


def assert_admissions(fx, expected):
    # A fast denial could otherwise shut down the worker before an erroneously
    # queued attempt reaches the provider. Read only aggregate counts in the
    # disposable store; terminal data still goes through the real web/tool path.
    [db] = (fx.home / '.local/share' / 'term-llm-blood').glob('web-jobs-*.sqlite3')
    conn = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        for table in ('b7b_owners', 'jobs_v2', 'job_runs_v2'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone() == (expected,), table
    finally:
        conn.close()


def check_denial(binary, step):
    with Fixture(scenario='deny_' + step, notify=True, hold_child=None) as fx, fx.serve(binary) as server:
        with watch_effect(fx.child_path, opens=True) as opened:
            sid, _ = queue(server, fx, opened, deny=step)
            no_notice(server, sid)
            assert_counts(fx, 2, 0)
            assert_admissions(fx, 0)
            assert not opened(), 'denied queue touched worker evidence'
        assert fx.child_value in fx.child_path.read_text(encoding='utf-8')


def check_queue_bounds(binary):
    with Controls(notify=True, hold_child=None) as fx, fx.serve(binary) as server:
        outside = fx.outside_workspace / fx.child_path.name
        with watch_effect(fx.child_path, opens=True) as opened, watch_effect(outside, opens=True) as escaped:
            blocked = ({'timeout': 9}, {'timeout': 3601}, {'cwd': str(fx.outside_workspace)})
            for index, override in enumerate(blocked, 1):
                sid, output = fx.probe(server, 'queue_agent', {**fx.queue_args, **override})
                assert re.search(r'invalid|unavailable|reject', output, re.I) and 'run_id' not in output, output
                no_notice(server, sid)
                assert_counts(fx, index * 2, 0)
                assert_admissions(fx, 0)
                assert not opened() and not escaped(), 'rejected scope or timeout touched evidence'


def check_opt_out(binary):
    with Controls(notify=False, hold_child='before_read') as fx, fx.serve(binary) as server:
        # Web installs may gain internal scheduling but never a jobs/program API.
        json_request(server, 'GET', '/v2/jobs', token=fx.token, status=404)
        json_request(server, 'POST', '/v2/jobs', token=fx.token, status=404,
                     payload={'name': 'must-not-be-created', 'runner_type': 'program'})
        with watch_effect(fx.child_path, opens=True) as opened:
            sid, _ = queue(server, fx, opened)
            fx.wait_held()
            assert_counts(fx, 2, 1)
            no_notice(server, sid)
            assert not opened(), 'held child read ran before the fixture released its request'
            started = time.monotonic()
            _, raw = fx.probe(server, 'wait_for_jobs',
                              {'run_ids': [fx.run_id], 'poll_interval_seconds': 3600},
                              sid=sid, success=True)
            [pending] = json.loads(raw)
            assert time.monotonic() - started < 8, 'requested poll cadence overrode the foreground bound'
            assert pending['run_id'] == fx.run_id and pending['status'] == 'running', pending
            assert not pending.get('response') and not pending.get('finished_at'), pending
            assert_counts(fx, 4, 1)
            assert not opened()
            no_notice(server, sid)
            fx.release_child()
            # Real terminal result is the paired control: an empty transcript
            # must not pass merely because the job never existed or failed.
            _, text, _ = plain_turn(server, fx, WAIT_PROMPT, sid=sid)
            assert text == fx.wait_answer and fx.child_value in text
            assert fx.wait_receipt['run_id'] == fx.run_id and fx.wait_receipt['status'] == 'succeeded'
            assert fx.wait_receipt['response'] == fx.child_answer
            no_notice(server, sid)
            excessive_batch(server, fx, sid, fx.run_id)
            no_notice(server, sid)
            assert_counts(fx, 8, 2)
            assert_admissions(fx, 1)
            assert opened() == [OPEN], 'opt-out run must read exactly once; wait must not launch again'


def chromium_history(server, fx, original, original_text, other, other_text):
    # Only ordinary browser navigation and bearer login against the real UI.
    # Keep both Chromium and the Playwright driver in the web agent fixture's private /tmp home.
    with patch.dict(os.environ, fx.env, clear=True), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path='/usr/bin/chromium', headless=True, env=fx.env,
            args=['--no-sandbox', '--disable-background-networking', '--no-proxy-server',
                  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'])
        try:
            context = browser.new_context(service_workers='block')
            try:
                restrict_browser(context, server.origin)
                page = context.new_page()
                page.set_default_timeout(5000)
                page.goto(f'{server.url}/chat/{original}', wait_until='domcontentloaded')
                expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible()
                page.get_by_label('Server token').fill(fx.token)
                page.get_by_role('button', name='Connect to server').click()
                assistant_text(page, original_text)
                for number, text in ((original, original_text), (other, other_text), (original, original_text)):
                    page.goto(f'{server.url}/chat/{number}', wait_until='domcontentloaded')
                    assistant_text(page, text)
                    expect(page.locator('article.message.job-notice')).to_have_count(int(number == original))
                    if number == original:
                        banner = page.locator('article.message.job-notice')
                        expect(banner).to_have_class(re.compile(r'\bjob-notice-failed\b'))
                        expect(banner).to_contain_text(CHILD_AGENT)
            finally:
                context.close()
        finally:
            browser.close()


def check_failed_and_isolated(binary):
    with Controls(scenario='failed', notify=True, hold_child='before_read') as fx, fx.serve(binary) as server:
        with watch_effect(fx.child_path, opens=True) as opened:
            sid, queued_text = queue(server, fx, opened)
            fx.wait_held()
            other, other_text, _ = plain_turn(server, fx, OTHER_PROMPT)
            assert other != sid and other_text
            assert_counts(fx, 3, 1)
            no_notice(server, sid)
            other_number = no_notice(server, other)
            assert not opened(), 'failed worker read before its held provider request finished'
            fx.release_child()
            original, notice = wait_notice(server, sid, fx, 'failed')
            assert not opened(), 'provider failure opened or modified evidence'
            assert no_notice(server, other) == other_number

            # A foreign exact ID and a genuinely missing ID disclose the same
            # diagnostic. A foreground response succeeds while the job failed.
            missing = fx.run_id[:-1] + ('a' if fx.run_id[-1] != 'a' else 'b')
            foreign_error = unavailable(server, fx, other, fx.run_id)
            assert unavailable(server, fx, other, missing) == foreign_error
            _, text, _ = plain_turn(server, fx, WAIT_PROMPT, sid=sid)
            assert text == fx.wait_answer
            result = fx.wait_receipt
            assert result['run_id'] == fx.run_id and result['status'] == 'failed', result
            assert result['error'] and not result.get('response') and fx.child_value not in json.dumps(result)
            _, messages = snapshot(server, sid)
            assert notices(messages) == [notice], 'wait duplicated or changed the terminal notice'
            assert no_notice(server, other) == other_number
            chromium_history(server, fx, original, queued_text, other_number, other_text)
            assert_counts(fx, 9, 1)
            assert_admissions(fx, 1)
            assert not opened(), 'terminal notice, foreign lookup, or reload retried the failed worker'
            provider_wire = json.dumps(fx.requests)
            assert fx.child_value not in provider_wire, 'failed run leaked file contents'
            [part] = notice['parts']
            assert json.dumps(part['text']) not in provider_wire, 'notification became provider context'


def alarm(_signal, _frame):
    raise TimeoutError('queue agent controls exceeded the disposable test deadline')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit('usage: python3 -B tests/jobs/test_queue_agent_controls.py /absolute/path/to/term-llm')
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(75)
    try:
        check_denial(sys.argv[1], 'launch')
        check_denial(sys.argv[1], 'scope')
        check_queue_bounds(sys.argv[1])
        check_opt_out(sys.argv[1])
        check_failed_and_isolated(sys.argv[1])
    finally:
        signal.alarm(0)
    print('OK: detached one-time denial and scope, opt-out completion, bounded lookup, failed notice, and other-chat isolation')
