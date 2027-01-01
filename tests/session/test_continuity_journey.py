#!/usr/bin/env python3
"""Native chat + real tools + real restart, with only a synthetic Responses peer."""

from contextlib import contextmanager
import ctypes
import os
import secrets
import struct
import sys

from continuity_fixture import (ContinuityFixture, DEVELOPER, MODEL, SYSTEM, calls, enable_continuity,
                         enable_profile, last_user, replay, require_binary, send,
                         tool_names, wire_route)


GOAL = 'Goal: reconcile the harbor survey and report only the second buoy observation.'
GOAL_REPLY = 'The harbor survey reconciliation is the active objective.'
GUIDANCE = 'Keep the harbor reconciliation objective and distinguish observations from estimates.'
WRITE_PROMPT = 'Create the survey marker exactly as specified for this workspace.'
WRITE_REPLY = 'The survey marker is in place;  reconciliation is still pending.'
READ_PROMPT = 'Read the second line of the observation sheet, without printing its value yet.'
READ_REPLY = 'The second-line observation is recorded;  now await the handoff.'
CHECK_PROMPT = 'Confirm we can continue with the saved observation without printing it yet.'
CHECK_REPLY = 'The working context is ready for handoff.'
RESUME_PROMPT = 'Report the original second-line observation now, without running tools.'
SUMMARY_PREFIX = '[Context Compaction]\n'

OPEN = 0x20
MOVED_TO = 0x80
CLOSE_WRITE = 0x08
OVERFLOW = 0x4000
EVENT = struct.Struct('iIII')


@contextmanager
def watch_workspace(workspace):
    """Count real atomic installs and opens (including an identical overwrite)."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), 'inotify_init1')
    try:
        if libc.inotify_add_watch(fd, os.fsencode(workspace), OPEN | MOVED_TO | CLOSE_WRITE) < 0:
            raise OSError(ctypes.get_errno(), 'inotify_add_watch')

        def drain():
            events = []
            while True:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    return events
                at = 0
                while at < len(data):
                    _, mask, _, size = EVENT.unpack_from(data, at)
                    at += EVENT.size
                    name = os.fsdecode(data[at:at + size].split(b'\0', 1)[0])
                    at += size
                    assert not mask & OVERFLOW, 'workspace write proof overflowed'
                    events.append((name, mask))

        yield drain
    finally:
        os.close(fd)


def pair(body, spec):
    """A genuine adjacent Responses pair, not a flattened assistant receipt."""
    marked = [(i, item['type']) for i, item in enumerate(body['input'])
              if item.get('call_id') == spec[0]]
    (call_index, call_type), (result_index, result_type) = marked
    assert (call_type, result_type) == ('function_call', 'function_call_output'), marked
    assert result_index == call_index + 1, marked
    return call_index, replay(body, spec)


def message(body, role, content):
    index, = (i for i, item in enumerate(body['input']) if item.get('type') == 'message'
              and item.get('role') == role and item.get('content') == content)
    return index


def profile_request(body, expected_tools):
    wire_route(body, MODEL)
    assert body['store'] is False
    assert tool_names(body) == expected_tools
    developer = body['input'][0]
    assert developer['type'] == 'message' and developer['role'] == 'developer', developer
    instructions = developer['content']
    assert instructions.count(SYSTEM) == instructions.count(DEVELOPER) == 1, instructions
    assert instructions.index(SYSTEM) < instructions.index(DEVELOPER), instructions
    assert all(item.get('role') not in ('developer', 'system') for item in body['input'][1:])
    return instructions


def journey(binary):
    # The unknown evidence is independent of every prompt, planned answer and
    # tool argument; it originates only in the real file read. Groups of short
    # digits aren't secret-looking tokens and have about 66 bits of entropy.
    evidence = ' '.join(f'{secrets.randbelow(10000):04d}' for _ in range(5))
    proof = f'Buoy observation {evidence}'
    source = 'survey-observation.txt'
    target = 'survey-marker.txt'
    write = ('call_survey_marker', 'write_file', {'path': target, 'content': 'Survey completed.\n'})
    read = ('call_survey_observation', 'read_file', {'path': source, 'start_line': 2, 'end_line': 2})
    tools = {'read_file', 'write_file'}
    # The long text is streamed as assistant answers, not pasted into the PTY.
    padding = [
        (f'Discuss draft survey checklist number {n}.', f'Draft checklist {n}.\n' +
         (f'Survey sketch {n}: compare the provisional shoreline readings and chart headings.\n' * 25) +
         f'Retired worksheet tail {n}.')
        for n in range(1, 9)
    ]
    replies = [(GOAL, GOAL_REPLY), *padding]
    precompact = len(replies) + 3  # continuation request containing the live read result
    compacted = precompact + 1
    resumed = compacted + 1

    def check_compacted(body, current, *, cold):
        profile_request(body, set() if cold else tools)
        summary, = (item for item in body['input'] if isinstance(item.get('content'), str)
                    and item['content'].startswith(SUMMARY_PREFIX))
        assert summary['type'] == 'message' and summary['role'] == 'user', summary
        brief = summary['content']
        assert GOAL in brief and GUIDANCE in brief, brief
        # No tool-result text may be duplicated into the summary or other text.
        assert evidence not in brief and not any(f'Retired worksheet tail {n}.' in brief
                                                  for n in range(1, 9)), brief
        ordered = [
            message(body, 'user', brief),
            message(body, 'user', WRITE_PROMPT),
            pair(body, write)[0],
            message(body, 'assistant', WRITE_REPLY),
            message(body, 'user', READ_PROMPT),
            pair(body, read)[0],
            message(body, 'assistant', READ_REPLY),
            message(body, 'user', CHECK_PROMPT),
        ]
        if cold:
            ordered.extend([message(body, 'assistant', CHECK_REPLY), message(body, 'user', current)])
        assert ordered == sorted(set(ordered)), ordered
        assert last_user(body) == current and body['input'][-1]['role'] == 'user'
        # Durable write receipts keep the path relative to the workspace.
        assert pair(body, write)[1] == f'Created new file: {target} (1 lines).', body['input']
        assert pair(body, read)[1] == pair(fx.wait_request(precompact, timeout=1), read)[1]
        assert sum(evidence in str(item) for item in body['input']) == 1
        assert not any(item.get('content') == GOAL for item in body['input'])

    def peer(body, index):
        prompt = last_user(body)
        if index < len(replies):
            profile_request(body, tools)
            assert prompt == replies[index][0]
            return replies[index][1]
        if index <= precompact:
            profile_request(body, tools)
            stage = index - len(replies)
            assert prompt == (WRITE_PROMPT if stage < 2 else READ_PROMPT)
            if stage == 0:
                return calls(write)
            if stage == 1:
                assert pair(body, write)[1] == f"Created new file: {(fx.cwd / target).resolve()} (1 lines)."
                return WRITE_REPLY
            if stage == 2:
                assert all(evidence not in str(item) for item in body['input'])
                return calls(read)
            assert pair(body, read)[1] == '2: ' + proof
            return READ_REPLY
        if index == compacted:
            check_compacted(body, CHECK_PROMPT, cold=False)
            return CHECK_REPLY
        assert index == resumed, ('unexpected replay or extra inference', index)
        check_compacted(body, RESUME_PROMPT, cold=True)
        # Answer from the actual restored wire receipt, not the test oracle.
        _, output = pair(body, read)
        assert output.startswith('2: ')
        return 'Original observation: ' + output.removeprefix('2: ')

    with ContinuityFixture(binary, peer, enabled=('read_file', 'write_file')) as fx:
        (fx.cwd / source).write_text(f'Heading\n{proof}\nIgnored footer\n', encoding='utf-8')
        destination = fx.cwd / target
        with watch_workspace(fx.cwd) as events:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                enable_continuity(tty, fx)
                for user, answer in replies:
                    send(tty, user)
                    tty.expect(answer.rsplit('\n', 1)[-1], timeout=5)
                    tty.expect_idle(timeout=5)
                send(tty, WRITE_PROMPT)
                tty.expect('Allow write_file?', timeout=6)
                tty.expect('y/n (Esc denies)', timeout=3)
                shown = tty.screen()
                assert target in shown and 'Survey completed.' in shown, shown
                assert fx.posts == len(replies) + 1 and not destination.exists()
                assert not any(name == target for name, _ in events())
                tty.send(b'y')
                tty.expect('reconciliation is still pending.', timeout=6)
                tty.expect_idle(timeout=5)
                assert [mask for name, mask in events() if name == target] == [MOVED_TO]
                assert destination.read_text(encoding='utf-8') == write[2]['content']
                events()  # Drop the test's own content-check open.

                send(tty, READ_PROMPT)
                tty.expect('now await the handoff.', timeout=6)
                tty.expect_idle(timeout=5)
                reads = [mask for name, mask in events() if name == source]
                assert any(mask & OPEN for mask in reads), reads
                assert fx.posts == compacted
                send(tty, '/compact ' + GUIDANCE)
                tty.expect('Compacted working context; local transcript unchanged.', timeout=5)
                tty.expect_idle(timeout=5)
                assert fx.posts == compacted, 'compaction made an unexpected provider request'
                send(tty, CHECK_PROMPT)
                tty.expect(CHECK_REPLY, timeout=6)
                tty.expect_idle(timeout=5)
                sizes = fx.request_bytes
                assert sizes[compacted] * 5 <= sizes[precompact] * 3, sizes
                send(tty, '/quit')
            assert tty.code == 0, 'first process did not actually exit'
            assert not [name for name, _ in events() if name in (source, target)]
            # Removing the original makes it impossible for a new read to
            # rediscover the unique observation; only durable context can.
            (fx.cwd / source).unlink()
            session_id = fx.session_id()
            with fx.launch('--resume=' + session_id, agent=None) as restarted:
                restarted.expect_idle(timeout=5)
                assert fx.posts == resumed, 'resume ran inference before the follow-up'
                assert 'Allow write_file?' not in restarted.screen()
                send(restarted, '/continuity status')
                restarted.expect('working context restored. No grants restored.', timeout=5)
                restarted.expect_idle(timeout=5)
                assert fx.posts == resumed
                assert not [name for name, _ in events() if name in (source, target)]
                send(restarted, RESUME_PROMPT)
                restarted.expect('Original observation: ' + proof, timeout=6)
                restarted.expect_idle(timeout=5)
                assert fx.posts == resumed + 1 and len(fx.requests) == resumed + 1
                assert fx.request_bytes[resumed] * 5 <= sizes[precompact] * 3, fx.request_bytes
                send(restarted, '/quit')
            assert restarted.code == 0 and restarted.pid != tty.pid
            assert fx.session_id() == session_id
            assert not [name for name, _ in events() if name in (source, target)]
            assert destination.read_text(encoding='utf-8') == write[2]['content']
            assert not (fx.cwd / source).exists()
    print(f'OK: real read + one approved atomic write; Responses bytes '
          f'{sizes[precompact]} -> {sizes[compacted]} live -> {fx.request_bytes[resumed]} resumed')


if __name__ == '__main__':
    journey(require_binary(sys.argv))
