#!/usr/bin/env python3
"""Exercise background solo and board teams through a real chat PTY."""

import argparse
import json
from pathlib import Path
import re
import secrets
import threading

from background_fixture import (BackgroundFixture, MODEL, READERS, WORKSPACE, approve_route, calls,
                        has_result, last_user, opt_in, replay, tool_names, wire_route)

BOARD = {'board_read', 'board_post'}
PARENT_PIN = 'chatgpt:' + MODEL
SOLO_PIN = 'chatgpt:gpt-6.2-sol-low'
WRITER_PIN = 'chatgpt:gpt-6.3-astra-high'
READER_PIN = SOLO_PIN


def send(tty, text):
    tty.send((text + '\r').encode())


def settle(tty, text):
    tty.expect(text, timeout=6)
    tty.expect_idle(timeout=6)


def gate(event, label):
    assert event.wait(16), f'{label} did not open'


def user_turns(body):
    return [item['content'] for item in body['input'] if item.get('role') == 'user']


def check_users(body, *expected):
    assert user_turns(body) == list(expected), body['input']


def paired(body, spec):
    """Check that replay retained the unique call and its ordered result."""
    result = json.loads(replay(body, spec))
    matched = [item for item in body['input'] if item.get('call_id') == spec[0]]
    assert [item['type'] for item in matched] == ['function_call', 'function_call_output'], matched
    return result


def target(receipt, kind):
    assert re.fullmatch(kind + r'-[1-9][0-9]*', receipt['handle']), receipt
    assert type(receipt['generation']) is int and receipt['generation'] == 1, receipt
    return {key: receipt[key] for key in ('handle', 'generation')}


def wait_call(key, handle, seconds=0):
    return (key, 'wait_agent', {**handle, 'wait': seconds})


def completion_label(handle):
    return f"Background {handle['handle']} (generation {handle['generation']}) completed."


def activity(fixture, count, prompts):
    requests = fixture.wait_posts(count)
    for prompt in prompts:
        assert sum(last_user(req) == prompt for req in requests) == 1, requests
    assert fixture.posts == len(requests) == count, (fixture.posts, requests)
    assert fixture.active == len(prompts), 'worker HTTP replies escaped their gates'


def solo(binary):
    start = 'Launch the solo background check.'
    status = 'Answer while the solo check is still held.'
    collect = 'Collect the solo result.'
    worker = 'Solo worker assignment.'
    worker_answer = 'Solo result ' + secrets.token_hex(8)
    launched = 'The solo launch returned.'
    responsive = 'The parent answered with the solo worker running.'
    finished = 'The solo result was collected.'
    release = threading.Event()
    spawn = ('solo_start', 'spawn_agent', dict(agent_name='developer', prompt=worker,
                                               background=True, model=SOLO_PIN, cwd=WORKSPACE))

    def reply(body, _index):
        prompt = last_user(body)
        if prompt == worker:
            check_users(body, worker)
            wire_route(body, SOLO_PIN)
            assert tool_names(body) == READERS, body.get('tools')
            gate(release, 'solo reply')
            return worker_answer
        wire_route(body, PARENT_PIN)
        if prompt == start:
            check_users(body, start)
            if not has_result(body, spawn):
                return calls(spawn)
            receipt = paired(body, spawn)
            target(receipt, 'agent')
            assert receipt['status'] == 'running' and receipt['model'] == SOLO_PIN, receipt
            return launched
        handle = target(paired(body, spawn), 'agent')
        if prompt == status:
            check_users(body, start, status)
            check = wait_call('solo_status', handle)
            if not has_result(body, check):
                return calls(check)
            receipt = paired(body, check)
            assert target(receipt, 'agent') == handle and receipt['status'] == 'running', receipt
            assert worker_answer not in json.dumps(receipt), receipt
            assert not release.is_set()
            return responsive
        assert prompt == collect, body['input']
        check_users(body, start, status, collect)
        check = wait_call('solo_wait', handle, 5)
        if not has_result(body, check):
            return calls(check)
        receipt = paired(body, check)
        assert target(receipt, 'agent') == handle and receipt['status'] == 'completed', receipt
        assert receipt['output'] == worker_answer and not receipt['error'], receipt
        return finished

    with BackgroundFixture(binary, reply) as fixture:
        (fixture.cwd / WORKSPACE).mkdir()
        with fixture.launch(cols=176, rows=42) as tty:
            try:
                opt_in(tty, fixture)
                send(tty, start)
                approve_route(tty, fixture, spawn[1], spawn[2], 1, contains=(SOLO_PIN,))
                settle(tty, launched)
                activity(fixture, 3, (worker,))
                send(tty, status)
                settle(tty, responsive)
                activity(fixture, 5, (worker,))
                release.set()
                send(tty, collect)
                settle(tty, finished)
                send(tty, '/quit')
            finally:
                release.set()
        assert fixture.posts == len(fixture.requests) == 7, fixture.requests
        assert [last_user(req) for req in fixture.requests if last_user(req) != worker] == [
            start, start, status, status, collect, collect,
        ], fixture.requests


def team(binary):
    start = 'Launch the two background board workers.'
    status = 'Check team status before either worker finishes.'
    writer = 'First board worker assignment.'
    reader = 'Second board worker assignment.'
    draft = 'Unsubmitted draft survives the wake.'
    launched = 'The board team launch returned.'
    responsive = 'Both workers are running and the parent answered.'
    woke = 'I received the board team completion.'
    submitted = 'I received your original draft.'
    marker = 'board-only-' + secrets.token_hex(8)
    writer_answer = 'The board writer posted its marker.'
    reader_answer = 'The board reader saw ' + marker
    spawn = ('team_start', 'swarm_run', dict(
        agents=[dict(agent='developer', prompt=writer, model=WRITER_PIN),
                dict(agent='developer', prompt=reader, model=READER_PIN)],
        background=True, wake=True, cwd=WORKSPACE,
    ))
    post = ('team_board_post', 'board_post', {'message': marker})
    read = ('team_board_read', 'board_read', {'after': 0})
    allow_post, posted, allow_finish = (threading.Event() for _ in range(3))
    wake_seen = threading.Event()

    def reply(body, _index):
        prompt = last_user(body)
        if prompt in (writer, reader):
            check_users(body, prompt)
            wire_route(body, WRITER_PIN if prompt == writer else READER_PIN)
            assert tool_names(body) == READERS | BOARD, body.get('tools')
            if prompt == writer:
                if has_result(body, post):
                    receipt = paired(body, post)
                    assert type(receipt['id']) is int and receipt['id'] > 0, receipt
                    posted.set()
                    return writer_answer
                assert marker not in json.dumps(body['input']), body['input']
                gate(allow_post, 'writer first reply')
                return calls(post)
            if has_result(body, read):
                page = paired(body, read)
                posts = [row for row in page['posts'] if row['from'] == 'w01']
                assert len(posts) == 1 and posts[0]['message'] == marker, page
                gate(allow_finish, 'reader final reply')
                return reader_answer
            assert marker not in json.dumps(body['input']), body['input']
            gate(posted, 'writer paired response')
            return calls(read)

        wire_route(body, PARENT_PIN)
        if prompt == start:
            check_users(body, start)
            if not has_result(body, spawn):
                return calls(spawn)
            receipt = paired(body, spawn)
            target(receipt, 'team')
            assert receipt['status'] in ('queued', 'running'), receipt
            return launched

        handle = target(paired(body, spawn), 'team')
        check = wait_call('team_status', handle)
        if prompt == draft:
            assert wake_seen.is_set(), 'draft was submitted before the consented wake'
            check_users(body, start, status, draft)
            return submitted
        assert prompt == status, body['input']
        check_users(body, start, status)
        if not has_result(body, check):
            return calls(check)
        receipt = paired(body, check)
        assert target(receipt, 'team') == handle and receipt['status'] == 'running', receipt
        assert [(m['id'], m['status']) for m in receipt['members']] == [
            ('w01', 'running'), ('w02', 'running'),
        ], receipt
        if not allow_finish.is_set():
            assert marker not in json.dumps(body['input']), body['input']
            return responsive
        # A completion must have actually reached the request, not just rendered
        # in the PTY or caused a second request with empty/phantom user input.
        event = completion_label(handle)
        events = body['input']
        notice_index, = (i for i, item in enumerate(events)
                         if item.get('role') == 'developer' and event in json.dumps(item))
        data_index, = (i for i, item in enumerate(events)
                       if item.get('role') == 'assistant'
                       and writer_answer in json.dumps(item) and reader_answer in json.dumps(item))
        assert notice_index < data_index, events
        privileged = [item for item in events if item.get('role') == 'developer']
        assert all(marker not in json.dumps(item) for item in privileged), privileged
        assert not wake_seen.is_set(), 'duplicate automatic continuation'
        wake_seen.set()
        return woke

    with BackgroundFixture(binary, reply) as fixture:
        (fixture.cwd / WORKSPACE).mkdir()
        with fixture.launch(cols=176, rows=42) as tty:
            try:
                opt_in(tty, fixture)
                send(tty, start)
                approve_route(tty, fixture, spawn[1], spawn[2], 1,
                              contains=(WRITER_PIN, READER_PIN))
                settle(tty, launched)
                activity(fixture, 4, (writer, reader))
                assert fixture.peak >= 2, 'no overlap between team workers'
                send(tty, status)
                settle(tty, responsive)
                activity(fixture, 6, (writer, reader))

                tty.send(draft.encode())
                tty.expect(draft, timeout=6)
                allow_post.set()
                requests = fixture.wait_posts(8)
                reader_requests = [req for req in requests if last_user(req) == reader]
                assert len(reader_requests) == 2 and has_result(reader_requests[-1], read), requests
                assert not wake_seen.is_set() and fixture.posts == 8, 'wake before team completion'

                # No keystrokes from here until completion; the idle editor
                # must autonomously wake and then restore the unsubmitted draft.
                allow_finish.set()
                settle(tty, woke)
                screen = tty.screen()
                wake_request = fixture.wait_posts(9)[8]
                notice = completion_label(target(paired(wake_request, spawn), 'team'))
                assert draft in screen and screen.count(notice) == 1, screen
                tty.read(.4)  # Give the idle completion poll another cycle.
                assert wake_seen.is_set() and fixture.posts == 9, fixture.requests
                tty.send(b'\r')
                settle(tty, submitted)
                send(tty, '/quit')
            finally:
                allow_post.set()
                posted.set()
                allow_finish.set()
        assert fixture.posts == len(fixture.requests) == 10, fixture.requests
        assert [last_user(req) for req in fixture.requests if last_user(req) not in (writer, reader)] == [
            start, start, status, status, status, draft,
        ], fixture.requests


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not args.binary.is_absolute():
        cli.error('binary must be an absolute path')
    solo(args.binary)
    team(args.binary)
    print('OK: running solo/team handles, concurrent board exchange, and one idle wake with draft intact')
