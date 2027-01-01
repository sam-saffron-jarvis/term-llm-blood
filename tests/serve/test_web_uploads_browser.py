#!/usr/bin/env python3
"""Exercise real native uploads, reload, and one scoped approval in Chromium."""

import base64
import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

from recovery_fixture import watch_effect
from web_agent_fixture import READ_ID, READ_PROMPT, receipt
from web_uploads_fixture import ATTACH_PROMPT, CONTINUE_PROMPT, Fixture
from test_web_agent_browser import (
    OPEN, WAIT, approval, assistant_text, decide, observed_posts, pending,
    restrict_browser, selected_request, state_path,
)


def screenshot(page, name, directory):
    if not directory:
        return
    dest = Path(directory).resolve()
    stage = Path(__file__).resolve().parents[2]
    assert dest.is_relative_to(stage), 'WEB_UPLOADS_SCREENSHOT_DIR must be inside stage'
    dest.mkdir(parents=True, exist_ok=True)
    path = (dest / f'{name}.png').resolve()
    assert path.is_relative_to(stage), 'screenshot file must be inside stage'
    page.screenshot(path=path, timeout=WAIT)


def send(page, text):
    page.get_by_role('textbox', name='Message', exact=True).fill(text)
    button = page.locator('#sendBtn')
    expect(button).to_be_enabled(timeout=WAIT)
    button.click()


def attach(page, paths):
    page.get_by_role('button', name='Add', exact=True).click()
    with page.expect_file_chooser() as opened:
        page.get_by_role('menuitem', name='Upload file', exact=True).click()
    chooser = opened.value
    assert chooser.is_multiple(), 'composer must allow both files in one selection'
    chooser.set_files([str(path) for path in paths])
    for path in paths:
        expect(page.get_by_role('button', name=f'Remove {path.name}', exact=True)).to_be_visible()
    expect(page.locator('#attachmentsStrip [role="status"]')).to_have_count(0)
    errors = page.locator('#attachmentsStrip [role="alert"]').all_text_contents()
    assert not errors, ('composer failed to prepare real files', errors)


def check_native_uploads(requests, server, fx, receipts):
    posts = observed_posts(requests, '/uploads')
    assert len(posts) == 2, 'one upload per physical file selection'
    expected = {
        fx.text_path.name: (fx.text_type, fx.text_bytes),
        fx.image_path.name: (fx.image_type, fx.image_bytes),
    }
    assert len(receipts) == 2
    metadata = {}
    for raw in receipts:
        data = base64.b64decode(raw['body']) if raw['base64Encoded'] else raw['body']
        result = json.loads(data)
        metadata[result['filename']] = result
    ids = set()
    for post in posts:
        assert urlsplit(post.url).path == server.base + '/uploads'
        assert post.header_value('authorization') == f'Bearer {fx.token}'
        name = unquote(post.headers['x-term-llm-upload-filename'])
        mime, data = expected.pop(name)
        assert post.headers['content-type'] == mime
        response = post.response()
        assert response and response.status == 201, 'native upload did not acknowledge the bytes'
        result = metadata[name]
        assert result['filename'] == name and result['media_type'] == mime
        assert result['size_bytes'] == len(data)
        assert re.fullmatch(r'upl_[A-Za-z0-9_-]{43}', result['upload_id'])
        ids.add(result['upload_id'])
    assert len(ids) == 2 and not expected
    return ids


def check_first_send(requests, fx, upload_ids):
    first, = observed_posts(requests, '/v1/responses')
    body = first.post_data_json
    # A single startup pin is represented by the empty browser selector.
    # Verify the effective identity in both the provider and session below.
    assert body['agent'] == ''
    first_post, = fx.requests
    fx.assert_attachments(first_post)
    message, = body['input']
    assert message['type'] == 'message' and message['role'] == 'user'
    parts = message['content']
    assert len(parts) == 3
    assert {part['upload_id'] for part in parts if part['type'] == 'input_upload'} == upload_ids
    assert {'type': 'input_text', 'text': ATTACH_PROMPT} in parts


def reload_attachments(page, server, fx, requests, *, after_read=False):
    page.wait_for_url(re.compile(r'/chat/chat/[1-9][0-9]*$'))
    original_url = page.url
    selector = urlsplit(original_url).path.rsplit('/', 1)[-1]
    selected = page.request.get(
        f'{server.url}/v1/sessions?selected_only=1&include_transcript=1'
        f'&include_widget_status=1&selected_session={selector}',
        headers={'Authorization': f'Bearer {fx.token}'}, max_redirects=0, timeout=WAIT,
    )
    assert selected.ok, selected.status
    identity = selected.json()['selected_session']
    session_id = identity['id']
    assert session_id and identity['agent'] == fx.agent

    # Completion also issues a selected-session GET. It can finish during
    # navigation, but belongs to the outgoing document. Require a new GET
    # after the reload starts, then read that same URL independently: CDP
    # may discard a response body as the old document is destroyed.
    start = len(requests)
    with page.expect_request(lambda r: (selected_request(r, session_id) or selected_request(r, selector))
                             and any(q.is_navigation_request() for q in requests[start:])) as reloaded:
        page.reload(wait_until='domcontentloaded')
    actual = reloaded.value.response()
    assert actual and actual.ok
    assert reloaded.value.url.startswith(server.url + '/v1/sessions?')
    assert reloaded.value.header_value('authorization') == f'Bearer {fx.token}'
    snapshot = page.request.get(reloaded.value.url, headers={'Authorization': f'Bearer {fx.token}'},
                                max_redirects=0, timeout=WAIT)
    assert snapshot.ok, snapshot.status
    data = snapshot.json()
    assert (data['selected_session']['id'], data['selected_session']['agent']) == (session_id, fx.agent)
    messages = data['selected_transcript']['bodies']['messages']
    users = [message for message in messages if message['role'] == 'user']
    assert len(users) == (2 if after_read else 1)
    user = users[0]
    if after_read:
        assert users[1]['parts'] == [{'type': 'text', 'text': READ_PROMPT}]
        assistant_text(page, fx.read_answer)
    parts = user['parts']
    assert any(part['type'] == 'text' and part['text'] == ATTACH_PROMPT for part in parts)
    by_name = {part.get('filename'): part for part in parts if part.get('filename')}
    assert set(by_name) == {fx.text_path.name, fx.image_path.name}
    doc = by_name[fx.text_path.name]
    image = by_name[fx.image_path.name]
    assert (doc['type'], doc['mime_type'], doc['size_bytes']) == ('file', fx.text_type, len(fx.text_bytes))
    assert (image['type'], image['mime_type'], image['size_bytes']) == (
        'image', fx.image_type, len(fx.image_bytes),
    )
    url = image['image_url']
    prefix = f'data:{fx.image_type};base64,'
    assert url.startswith(prefix) and len(url) <= len(prefix) + 4 * ((len(fx.image_bytes) + 2) // 3)
    assert base64.b64decode(url[len(prefix):], validate=True) == fx.image_bytes
    assert fx.marker not in str(parts), 'the historical text chip exposed upload contents'
    assistant_text(page, fx.attach_answer)
    turn = page.locator('article.message.user').filter(has_text=ATTACH_PROMPT)
    chip = turn.locator('.message-file').filter(has_text=fx.text_path.name)
    expect(chip).to_be_visible()
    expect(chip).not_to_have_class(re.compile(r'\bis-reference\b'))
    img = turn.get_by_role('img', name=fx.image_path.name, exact=True)
    expect(img).to_be_visible()
    img.scroll_into_view_if_needed()
    # <img> may exist even with an unauthorized or corrupt source; require decode.
    expect(img).to_have_attribute('src', url)
    handle = img.element_handle()
    page.wait_for_function('(image) => image.complete && image.naturalWidth > 0', arg=handle)
    assert img.evaluate('(image) => [image.naturalWidth, image.naturalHeight]') == [
        fx.image_width, fx.image_height,
    ]
    assert page.url == original_url
    return session_id, original_url


def login(page, server, fx):
    page.goto(server.url + '/', wait_until='domcontentloaded')
    expect(page.get_by_role('heading', name='Connect to your server')).to_be_visible()
    page.get_by_label('Server token').fill(fx.token)
    page.get_by_role('button', name='Connect to server').click()
    expect(page.locator('.new-chat-agent-pinned .new-chat-project-value')).to_have_text(fx.agent)


def run_browser(page, server, fx, screenshots):
    page.set_default_timeout(WAIT)
    requests = []
    page.on('request', lambda request: requests.append(request))
    login(page, server, fx)

    # Chromium can evict Blob XHR responses from the inspector cache.
    # Observe each real response as it arrives and continue it unchanged;
    # do not synthesize, modify, or replay any request or response.
    observer = page.context.new_cdp_session(page)
    receipts = []

    def received(event):
        identity = {'requestId': event['requestId']}
        try:
            receipts.append(observer.send('Fetch.getResponseBody', identity))
        finally:
            observer.send('Fetch.continueResponse', identity)

    observer.on('Fetch.requestPaused', received)
    observer.send('Fetch.enable', {'patterns': [
        {'urlPattern': server.url + '/uploads', 'requestStage': 'Response'},
    ]})
    original_entries = sorted(p.name for p in fx.workspace.iterdir())
    with watch_effect(fx.read_path, opens=True) as read_events:
        attach(page, [fx.text_path, fx.image_path])
        upload_ids = check_native_uploads(requests, server, fx, receipts)
        observer.detach()
        assert fx.posts == 0 and not read_events(), 'file selection must not call the provider or the tool'
        send(page, ATTACH_PROMPT)
        assistant_text(page, fx.attach_answer)
        check_first_send(requests, fx, upload_ids)
        assert not read_events(), 'attachments must not grant or trigger a workspace read'

        session_id, original_url = reload_attachments(page, server, fx, requests)
        assert fx.posts == 1 and not read_events()
        assert len(observed_posts(requests, '/uploads')) == 2
        assert len(observed_posts(requests, '/v1/responses')) == 1
        screenshot(page, 'attachments-reloaded', screenshots)

        send(page, READ_PROMPT)
        modal = approval(page, fx.read_path)
        state = page.request.get(
            server.origin + state_path(session_id),
            headers={'Authorization': f'Bearer {fx.token}'}, max_redirects=0, timeout=WAIT,
        )
        assert state.ok, state.status
        assert fx.posts == 2 and not read_events(), 'tool ran without the explicit decision'
        assert not observed_posts(requests, '/approval')
        fx.assert_attachments(fx.requests[1], latest=False)
        decide(page, modal, session_id, 'Approve', 0, pending(state.json()))
        assistant_text(page, fx.read_answer)
        assert read_events() == [OPEN], 'Allow once must cause exactly one actual open'
        assert fx.posts == 3
        fx.assert_attachments(fx.requests[2], latest=False)
        assert fx.read_value in receipt(fx.requests[2]['messages'], READ_ID, 'read_file',
                                        {'path': fx.read_path.name})

        assert reload_attachments(page, server, fx, requests, after_read=True) == (session_id, original_url)
        assert fx.posts == 3 and not read_events(), 'reload repeated an approved read'
        send(page, CONTINUE_PROMPT)
        assistant_text(page, fx.continue_answer)
        assert fx.posts == 4 and not read_events(), 'continuation duplicated a tool effect'
        fx.assert_attachments(fx.requests[3], latest=False)
        assert page.url == original_url
        assert sorted(p.name for p in fx.workspace.iterdir()) == original_entries
        screenshot(page, 'continued', screenshots)

    assert len(observed_posts(requests, '/uploads')) == 2, 'reload/continuation re-uploaded files'
    assert len(observed_posts(requests, '/approval')) == 1
    assert not observed_posts(requests, '/cancel')
    _first, *following = observed_posts(requests, '/v1/responses')
    assert len(following) == 2, 'each send must have exactly one response POST'
    for req, prompt in zip(following, (READ_PROMPT, CONTINUE_PROMPT)):
        body = req.post_data_json
        assert body['previous_response_id']
        message, = body['input']
        assert message['role'] == 'user' and message['content'] == prompt
    fx.assert_clean()


def browser_check(executable, run, **fixture_options):
    with Fixture(**fixture_options) as fx, fx.serve(executable) as server:
        # Both Node and Chromium get a fresh home and temp directory; neither
        # reads the operator's live browser profile or environment credentials.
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
                    run(context.new_page(), server, fx)
                finally:
                    context.close()
            finally:
                browser.close()


def main(executable):
    screenshots = os.environ.get('WEB_UPLOADS_SCREENSHOT_DIR')
    browser_check(executable, lambda page, server, fx: run_browser(page, server, fx, screenshots))
    print('OK: Chromium selected and sent real UTF-8 and PNG files, rendered attachments after reload, '
          'and continued the same named-agent session with exactly one explicit read effect')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: test_web_uploads_browser.py /absolute/path/to/term-llm')
    main(sys.argv[1])
