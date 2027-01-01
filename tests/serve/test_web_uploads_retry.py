#!/usr/bin/env python3
"""A rejected over-limit turn must leave the composer's upload references usable."""
from pathlib import Path
import sys

from playwright.sync_api import expect

from web_agent_fixture import SYSTEM, text_content
from test_web_agent_browser import WAIT, assistant_text, observed_posts, request_path
from test_web_uploads_browser import attach, browser_check, login, send


def prompt(batch):
    return f'Inspect batch {batch}.'


def sample(batch, item):
    return f'Batch {batch}, item {item}: '.ljust(65536, 'x')


def reply(body, index):
    assert any(m['role'] == 'system' and SYSTEM in text_content(m) for m in body['messages'])
    users = [m['content'] for m in body['messages'] if m['role'] == 'user']
    assert len(users) == index + 1 and index < 4
    for batch, parts in enumerate(users):
        count = 4 if batch < 3 else 3
        assert len(parts) == count + 1 and parts[-1]['text'] == prompt(batch)
        for item in range(count):
            assert sample(batch, item) in parts[item]['text'], 'lost or reordered document'
    return f'Accepted batch {index}.'


def submit(page, text):
    with page.expect_response(lambda r: r.request.method == 'POST' and
                              request_path(r.request) == '/chat/v1/responses') as response:
        send(page, text)
    return response.value


def ids(response):
    message, = response.request.post_data_json['input']
    return [p['upload_id'] for p in message['content'] if p['type'] == 'input_upload']


def exercise(page, server, fx):
    page.set_default_timeout(WAIT)
    requests = []
    page.on('request', lambda request: requests.append(request))
    login(page, server, fx)
    for batch in range(4):
        paths = []
        for item in range(4):
            path = fx.text_path.parent / f'batch-{batch}-{item}.txt'
            path.write_bytes(sample(batch, item).encode())
            paths.append(path)
        attach(page, paths)
        response = submit(page, prompt(batch))
        if batch < 3:
            assert response.status == 200, response.status
            assistant_text(page, f'Accepted batch {batch}.')
            if batch == 0:
                original = page.url
            assert page.url == original and fx.posts == batch + 1

    assert response.status == 413 and fx.posts == 3, (response.status, fx.posts)
    assert 'reduce the batch' in response.json()['error']['message'].lower()
    rejected_ids = ids(response)
    assert len(set(rejected_ids)) == 4
    assert len(observed_posts(requests, '/uploads')) == 16
    page.get_by_role('button', name=f'Remove {paths[-1].name}', exact=True).click()
    expect(page.get_by_role('button', name=f'Remove {paths[-1].name}', exact=True)).to_have_count(0)
    retry = submit(page, prompt(3))
    assert ids(retry) == rejected_ids[:3], 'retry replaced the original uploads'
    assert retry.status == 200, ('reduced batch rejected', retry.status, fx.posts)
    assistant_text(page, 'Accepted batch 3.')
    assert fx.posts == 4 and page.url == original
    assert len(observed_posts(requests, '/uploads')) == 16
    assert len(observed_posts(requests, '/v1/responses')) == 5
    fx.assert_clean()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit('usage: test_web_uploads_retry.py /absolute/path/to/term-llm')
    browser_check(sys.argv[1], exercise, reply=reply)
    print('OK: Chromium 413 caused no provider POST; three original chips retried without re-upload')
