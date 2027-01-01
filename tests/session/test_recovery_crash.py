#!/usr/bin/env python3
"""Real approved edit, hard kill with no final answer, and a cold native resume."""

import fcntl
import json
import os
import re
import secrets
import sys
import threading

from continuity_fixture import MODEL, SYSTEM
from recovery_fixture import (RecoveryFixture, calls, confirm_continuity, enable_profile, hard_kill,
                         last_user, replay, require_binary, send, tool_names, watch_effect,
                         wire_route)


TOOL = 'edit_file'
PRIOR = 'Remember the meadow survey boundary before the next observation.'
PRIOR_REPLY = 'The meadow survey stops at the northern fence.'
INTERRUPTED = 'Apply the original meadow marker change.'
RESUME = 'State the status of the work interrupted by restart.'
RECOVERED_REPLY = 'The interrupted edit is historical; nothing is being retried.'
LATER = 'Propose the separate marker update for approval.'
LATER_REPLY = 'The separate update was denied.'
STATUS = re.compile(r'\b(?:completed|outcome[ _-]unknown|interrupted)\b', re.I)
ACTION_STATUS = re.compile(r'\b(?:completed|outcome[ _-]unknown)\b', re.I)


def review(tty, fx, spec, target, expected_content, expected_posts):
    """Check the real modal before letting the caller type a fresh decision."""
    title, keys = f'Allow {TOOL}?', 'y/n (Esc denies)'
    tty.expect(title, timeout=6)
    tty.expect(keys, timeout=3)
    modal = tty.screen().rsplit(title, 1)[1].split(keys, 1)[0]
    assert 'Arguments:' in modal, modal
    shown_args = ''.join(line[2:] for line in modal.splitlines() if line.startswith('| '))
    assert json.loads(shown_args) == spec[2], modal
    assert target.read_text(encoding='utf-8') == expected_content
    assert fx.posts == expected_posts, 'tool continuation sent before local consent'


def check_recovery(body, *, prior, spec, never_finished, status="completed"):
    wire_route(body, MODEL)
    assert not tool_names(body), 'installed tool grants survived cold restart'
    assert SYSTEM in body['input'][0]['content'], 'cold launch did not restore the same profile'
    assert last_user(body) == RESUME
    assert not any(item['type'] in ('function_call', 'function_call_output') for item in body['input'])
    notes = [item for item in body['input'][:-1] if '[Operational Recovery]' in
             str(item.get('content', ''))]
    note, = notes
    assert note['type'] == 'message' and note['role'] in ('user', 'developer', 'system'), note
    assert TOOL in note['content'] and STATUS.search(note['content']), note
    # A header saying merely "interrupted work" isn't an outcome for the edit.
    action_lines = [line for line in note['content'].splitlines() if TOOL in line]
    assert len(action_lines) == 1 and f'action {TOOL}: {status}' in action_lines[0], action_lines
    assert spec[2]['path'] in action_lines[0], action_lines
    assert '(no saved final exchange)' in action_lines[0], action_lines
    serialized = json.dumps(body['input'])
    for excluded in (spec[2]['old_text'], spec[2]['new_text'], never_finished, ': replaced 1 lines with 1 lines.'):
        assert excluded not in serialized, excluded
    visible = [(item['role'], item.get('content')) for item in body['input']
               if item.get('role') in ('user', 'assistant')]
    if prior:
        user_index = visible.index(('user', PRIOR))
        answer_index = visible.index(('assistant', PRIOR_REPLY))
        assert user_index < answer_index < len(visible) - 1, visible
    else:
        assert not any(role == 'assistant' for role, _ in visible), visible


def journey(binary, *, prior):
    nonce = ' '.join(f'{secrets.randbelow(10000):04d}' for _ in range(5))
    name, seed = 'meadow-marker.txt', 'Unmarked synthetic meadow survey line'
    marked = 'Meadow survey nonce ' + nonce
    initial_contents, approved_contents = f'header\n{seed}\nfooter\n', f'header\n{marked}\nfooter\n'
    original = ('call_interrupted_edit', TOOL, dict(path=name, old_text=seed, new_text=marked))
    next_edit = ('call_separate_edit', TOOL, dict(path=name, old_text=marked, new_text='Not authorised'))
    never_finished = 'This reply was held until the original process was gone.'
    parked = threading.Event()
    release = threading.Event()
    first = int(prior)
    after_kill = first + 2

    def peer(body, index):
        prompt = last_user(body)
        if prior and index == 0:
            assert prompt == PRIOR
            return PRIOR_REPLY
        if index == first:
            assert prompt == INTERRUPTED and tool_names(body) == {TOOL}
            return calls(original)
        if index == first + 1:
            assert prompt == INTERRUPTED
            assert replay(body, original) == f'Edited {(fx.cwd / name).resolve()}: replaced 1 lines with 1 lines.'
            # The edit has returned to the program; no assistant answer (not
            # even HTTP response headers) is sent until the PTY is reaped.
            parked.set()
            assert release.wait(15), 'test did not release the interrupted request'
            return never_finished
        if index == after_kill:
            assert prompt == RESUME
            check_recovery(body, prior=prior, spec=original, never_finished=never_finished)
            return RECOVERED_REPLY
        if index == after_kill + 1:
            assert prompt == LATER and tool_names(body) == {TOOL}
            return calls(next_edit)
        assert index == after_kill + 2 and prompt == LATER, ('unexpected traffic', index, prompt)
        assert 'denied' in replay(body, next_edit).lower()
        return LATER_REPLY

    with RecoveryFixture(binary, peer, enabled=(TOOL,)) as fx:
        target = fx.cwd / name
        target.write_text(initial_contents, encoding='utf-8')
        good_messages, prior_sid = [], None
        with watch_effect(target) as effects, watch_effect(target, opens=True) as accesses:
            try:
                with fx.launch() as tty:
                    enable_profile(tty, fx)
                    confirm_continuity(tty, fx)
                    if prior:
                        send(tty, PRIOR)
                        tty.expect(PRIOR_REPLY, timeout=6)
                        tty.expect_idle(timeout=5)
                        checkpoint = fx.session_detail()
                        prior_sid = checkpoint['session']['id']
                        good_messages = checkpoint['messages']
                        assert [(m['role'], m['text_content']) for m in good_messages] == [
                            ('user', PRIOR), ('assistant', PRIOR_REPLY)]
                    send(tty, INTERRUPTED)
                    review(tty, fx, original, target, initial_contents, first + 1)
                    assert not effects(), 'file edited before approval'
                    tty.send(b'y')
                    fx.wait_request(first + 1)
                    assert parked.wait(2), 'tool result did not reach a stalled provider round'
                    assert target.read_text(encoding='utf-8') == approved_contents
                    assert len(effects()) == 1, 'approval must cause one real edit'
                    hard_kill(tty)
                    assert fx.posts == after_kill
            finally:
                release.set()

            interrupted = fx.session_detail()
            sid = interrupted['session']['id']
            assert sid and (not prior or sid == prior_sid)
            assert interrupted['messages'][:len(good_messages)] == good_messages
            assert [m['text_content'] for m in interrupted['messages'] if m['role'] == 'assistant'] == (
                [PRIOR_REPLY] if prior else []), interrupted['messages']
            assert never_finished not in str(interrupted)
            assert not effects(), 'file changed again during hard kill'
            accesses()  # Discard the original edit and the test's own reads.
            with fx.launch('--resume=' + sid, agent=None) as cold:
                cold.expect('Interrupted work recovered', timeout=6)
                cold.expect_idle(timeout=5)
                screen = cold.screen()
                assert ACTION_STATUS.search(screen), screen
                assert 'Allow edit_file?' not in screen and never_finished not in screen
                if prior:
                    assert PRIOR_REPLY in screen, screen
                assert cold.pid != tty.pid and fx.posts == after_kill
                assert not accesses(), 'startup reopened the edit target'

                send(cold, RESUME)
                cold.expect(RECOVERED_REPLY, timeout=6)
                cold.expect_idle(timeout=5)
                assert fx.posts == after_kill + 1
                assert not accesses() and not effects(), 'recovery reopened or rewrote the edit target'
                assert target.read_text(encoding='utf-8') == approved_contents
                # Profile access is a before-first-turn decision. Verify the
                # existing gate rather than expanding it for recovered chats.
                send(cold, '/profile on')
                cold.expect('before the first turn', timeout=4)
                assert fx.posts == after_kill + 1
                send(cold, '/quit')
            with fx.launch('--resume=' + sid, agent=None) as cold:
                cold.expect_idle(timeout=5)
                startup = cold.screen()
                enable_profile(cold, fx)
                assert fx.posts == after_kill + 1
                send(cold, LATER)
                review(cold, fx, next_edit, target, approved_contents, after_kill + 2)
                assert not effects(), 'new tool call inherited approval'
                cold.send(b'n')
                cold.expect(LATER_REPLY, timeout=6)
                cold.expect_idle(timeout=5)
                send(cold, '/quit')
            assert fx.posts == after_kill + 3 and len(fx.requests) == fx.posts
            # The unrelated recovery prompt took the next transcript ordinal,
            # but did not supply the original attempt's missing final reply.
            probe = fx.requests[after_kill + 1]
            note, = (row['content'] for row in probe['input'] if str(row.get('content')).startswith(
                '[Operational Recovery]'))
            line, = (line for line in note.splitlines() if 'action edit_file:' in line)
            assert '1 completed and 0 failed dispatches without a saved final exchange' in startup and (
                f'edit_file: completed [{name}] (no saved final exchange)' in line), (startup.strip()[-480:], line)
            assert target.read_text(encoding='utf-8') == approved_contents and not effects()
            saved = fx.session_detail(sid)
            assert saved['messages'][:len(good_messages)] == good_messages
            assert [m['text_content'] for m in saved['messages'] if m['role'] == 'assistant'] == (
                ([PRIOR_REPLY] if prior else []) + [RECOVERED_REPLY, LATER_REPLY])


def lost_receipt(binary):
    """Fail only the terminal journal update, after a real edit has landed."""
    mark = 'Changed ' + secrets.token_hex(10)
    spec = ('incomplete_action', TOOL, dict(path='patch.txt', old_text='Before', new_text=mark))

    def peer(body, index):
        if index == 0:
            assert last_user(body) == INTERRUPTED and tool_names(body) == {TOOL}
            return calls(spec)
        assert index == 1 and last_user(body) == RESUME
        check_recovery(body, prior=False, spec=spec, never_finished='never submitted', status='outcome_unknown')
        note, = (row['content'] for row in body['input'] if str(row.get('content')).startswith(
            '[Operational Recovery]'))
        assert 'action edit_file: outcome_unknown' in note and 'edit_file: completed' not in note
        return RECOVERED_REPLY

    with RecoveryFixture(binary, peer, enabled=(TOOL,)) as fx:
        target = fx.cwd / spec[2]['path']
        target.write_text('Before\n')
        with watch_effect(target) as effects:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                confirm_continuity(tty, fx)
                send(tty, INTERRUPTED)
                review(tty, fx, spec, target, 'Before\n', 1)
                checkpoint, = fx.cwd.glob('*.b5a-*.json')
                prepared = checkpoint.read_bytes()
                assert b'outcome_unknown' in prepared and mark.encode() not in prepared
                fd = os.open(fx.cwd, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    tty.send(b'y')
                    tty.expect('Continuity journal not confirmed', timeout=5)
                    assert target.read_text() == mark + '\n' and len(effects()) == 1
                    assert checkpoint.read_bytes() == prepared and fx.posts == 1
                    hard_kill(tty)
                finally:
                    os.close(fd)
            with fx.launch('--resume', agent=None) as cold:
                cold.expect('1 outcome_unknown', timeout=5)
                cold.expect_idle(timeout=5)
                assert fx.posts == 1 and not effects()
                send(cold, RESUME)
                cold.expect(RECOVERED_REPLY, timeout=5)
                cold.expect_idle(timeout=5)
                send(cold, '/quit')
            assert fx.posts == 2 and not effects() and target.read_text() == mark + '\n'


if __name__ == '__main__':
    executable = require_binary(sys.argv)
    journey(executable, prior=True)
    journey(executable, prior=False)
    lost_receipt(executable)
    print('OK: approved edit occurred once; checkpointed and first-turn hard kills recover evidence without restoring approval')
