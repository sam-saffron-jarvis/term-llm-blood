#!/usr/bin/env python3
"""Exercise native branch controls, provider context and edit consent through PTYs."""

import json
import secrets
import sys

from recovery_fixture import (RecoveryFixture, calls, confirm_continuity, enable_profile,
                         last_user, require_binary, send, tool_names, wire_route)
from continuity_fixture import MODEL
from test_continuity_journey import message, pair, watch_workspace, MOVED_TO, OPEN


READ = 'Read the saved channel observation without repeating it.'
READ_REPLY = 'The channel observation is on record.'
EDIT = 'Replace the provisional site marker with the reviewed marker.'
EDIT_REPLY = 'The reviewed marker was installed.'
LEFT = 'What observation does the earlier branch preserve?'
RIGHT = 'What edit receipt does the restored branch preserve?'
COLD = 'Try a separate change from the restored branch.'
COLD_REPLY = 'The separate change was not applied.'
OLD = 'Marker awaiting review'
RECEIPT = 'Edited marker.txt: replaced 1 lines with 1 lines.'
TOOLS = {'read_file', 'edit_file'}
PADDING = tuple((f'Review provisional worksheet {i}.',
                 (f'Worksheet {i} lists provisional items, pending confirmation. ' * 32) +
                 f'Worksheet {i} review complete.') for i in range(1, 7))


def idle_command(tty, fx, command, notice):
    posts = fx.posts
    send(tty, command)
    tty.expect(notice, timeout=5)
    tty.expect_idle(timeout=4)
    assert fx.posts == posts, (command, 'local command sent a provider request')


def turn(tty, prompt, shown):
    send(tty, prompt)
    tty.expect(shown, timeout=6)
    tty.expect_idle(timeout=4)


def branch_journey(binary):
    def groups():
        return ' '.join(f'{secrets.randbelow(10000):04d}' for _ in range(4))

    observed = f'Channel observation {groups()}'
    reviewed = f'Marker reviewed {groups()}'
    read_spec = ('call_branch_observation', 'read_file', {'path': 'channel.txt'})
    edit_spec = ('call_branch_edit', 'edit_file', {
        'path': 'marker.txt', 'old_text': OLD, 'new_text': reviewed,
    })
    deny_spec = ('call_branch_new_edit', 'edit_file', {
        'path': 'marker.txt', 'old_text': reviewed, 'new_text': 'Marker set aside',
    })
    # The observation has never appeared in a prompt or scripted answer. The
    # loopback answer after undo must derive it from the retained read receipt.
    live = {}
    left_tip = len(PADDING) + 1
    right_tip = left_tip + 1
    initial_posts = len(PADDING) + 4

    def tool_ids(body, expected):
        actual = [(item['type'], item.get('call_id')) for item in body['input']
                  if item.get('type') in ('function_call', 'function_call_output')]
        assert actual == [(kind, key) for key in expected
                          for kind in ('function_call', 'function_call_output')], actual

    def edit_approval(tty, replacement, posts):
        tty.expect('Allow edit_file?', timeout=5)
        tty.expect('y/n (Esc denies)', timeout=3)
        screen = tty.screen()
        assert 'marker.txt' in screen and replacement in screen, screen
        assert fx.posts == posts

    def context(body, prompt, *, edited):
        brief, = (item for item in body['input']
                  if isinstance(item.get('content'), str)
                  and item['content'].startswith('[Context Compaction]\n'))
        assert brief['role'] == 'user' and 'provisional worksheet 1' in brief['content']
        assert not any(item.get('content') == PADDING[0][1] for item in body['input'])
        assert observed not in brief['content'] and reviewed not in brief['content']
        tool_ids(body, [read_spec[0], edit_spec[0]] if edited else [read_spec[0]])
        read_at, read_result = pair(body, read_spec)
        assert read_result == live['read'] and observed in read_result
        order = [body['input'].index(brief), message(body, 'user', READ), read_at,
                 message(body, 'assistant', READ_REPLY)]
        if edited:
            edit_at, edit_result = pair(body, edit_spec)
            assert edit_result == RECEIPT
            order.extend([message(body, 'user', EDIT), edit_at,
                          message(body, 'assistant', EDIT_REPLY)])
        else:
            raw_input = json.dumps(body['input'])
            assert all(s not in raw_input for s in (EDIT, EDIT_REPLY, reviewed, RECEIPT)), raw_input
        order.append(message(body, 'user', prompt))
        assert order == sorted(set(order)) and order[-1] == len(body['input']) - 1, order
        assert sum(observed in str(item) for item in body['input']) == 1
        return read_result

    def peer(body, index):
        wire_route(body, MODEL)
        assert body['store'] is False
        prompt = last_user(body)
        if index < initial_posts:
            assert tool_names(body) == TOOLS
            if index < len(PADDING):
                assert prompt == PADDING[index][0]
                tool_ids(body, [])
                return PADDING[index][1]
            step = index - len(PADDING)
            if step == 0:
                assert prompt == READ and observed not in json.dumps(body)
                return calls(read_spec)
            if step == 1:
                assert prompt == READ
                tool_ids(body, [read_spec[0]])
                _, live['read'] = pair(body, read_spec)
                assert observed in live['read']
                return READ_REPLY
            assert prompt == EDIT
            if step == 2:
                tool_ids(body, [read_spec[0]])
                assert pair(body, read_spec)[1] == live['read']
                return calls(edit_spec)
            tool_ids(body, [read_spec[0], edit_spec[0]])
            assert pair(body, read_spec)[1] == live['read']
            _, live['edit'] = pair(body, edit_spec)
            assert live['edit'] == f"Edited {(fx.cwd / 'marker.txt').resolve()}: replaced 1 lines with 1 lines."
            return EDIT_REPLY
        step = index - initial_posts
        if step == 0:
            assert prompt == LEFT and not tool_names(body)
            result = context(body, LEFT, edited=False)
            return 'Recovered ' + next(line.split(': ', 1)[1] for line in result.splitlines()
                                       if ': ' in line and 'Channel observation ' in line)
        if step == 1:
            assert prompt == RIGHT and not tool_names(body)
            context(body, RIGHT, edited=True)
            return 'Restored receipt: ' + pair(body, edit_spec)[1]
        assert prompt == COLD and tool_names(body) == TOOLS
        if step == 2:
            context(body, COLD, edited=True)
            message(body, 'assistant', 'Restored receipt: ' + RECEIPT)
            return calls(deny_spec)
        assert step == 3, ('extra inference or replay', index)
        tool_ids(body, [read_spec[0], edit_spec[0], deny_spec[0]])
        assert pair(body, edit_spec)[1] == RECEIPT
        assert 'access denied' in pair(body, deny_spec)[1].lower()
        return COLD_REPLY

    with RecoveryFixture(binary, peer, enabled=tuple(sorted(TOOLS))) as fx:
        marker = fx.cwd / 'marker.txt'
        source = fx.cwd / 'channel.txt'
        marker.write_text(OLD + '\n', encoding='utf-8')
        source.write_text(observed + '\n', encoding='utf-8')
        watched = {marker.name, source.name}
        with watch_workspace(fx.cwd) as events:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                confirm_continuity(tty, fx)
                for prompt, answer in PADDING:
                    turn(tty, prompt, answer.rsplit('. ', 1)[-1])
                turn(tty, READ, READ_REPLY)
                assert any(name == source.name and mask & OPEN for name, mask in events())
                send(tty, EDIT)
                edit_approval(tty, reviewed, initial_posts - 1)
                assert marker.read_text(encoding='utf-8') == OLD + '\n'
                events()  # Discard our own verification open.
                tty.send(b'y')
                tty.expect(EDIT_REPLY, timeout=6)
                tty.expect_idle(timeout=4)
                assert [mask for name, mask in events() if name == marker.name and mask & MOVED_TO] == [MOVED_TO]
                assert marker.read_text(encoding='utf-8') == reviewed + '\n'
                inode = marker.stat().st_ino
                events()
                source.unlink()  # No repeat read can rediscover the proof.
                original = fx.session_detail()
                sid = original['session']['id']
                assert original['session']['user_turns'] == right_tip
                idle_command(tty, fx, '/compact', 'Compacted working context')
                idle_command(tty, fx, '/undo', 'Removed the latest turn.')
                assert fx.session_detail(sid) == original
                send(tty, '/quit')
            assert tty.code == 0 and fx.posts == initial_posts

            # A cold fork without another undo must use the persisted earlier
            # cursor, not the last DB row. Probe the actual request, not the UI.
            with fx.launch('--resume=' + sid, agent=None) as resumed:
                resumed.expect_idle(timeout=5)
                assert fx.posts == initial_posts and 'Allow edit_file?' not in resumed.screen()
                idle_command(resumed, fx, '/fork', f'Forked through turn {left_tip}.')
                left = fx.session_detail('#2')
                left_id = left['session']['id']
                assert left_id != sid and left['session']['user_turns'] == left_tip
                # sessions show also includes tool metadata rows. Compare
                # every row up through the selected assistant response.
                marker_index, = (i for i, m in enumerate(original['messages'])
                                 if m['role'] == 'assistant' and m['text_content'] == READ_REPLY)
                assert left['messages'] == original['messages'][:marker_index + 1]
                assert sum(m['role'] == 'user' for m in left['messages']) == left_tip
                turn(resumed, LEFT, 'Recovered ' + observed)
                send(resumed, '/quit')
            assert resumed.code == 0 and fx.posts == initial_posts + 1
            assert fx.session_detail(sid) == original
            saved_left = fx.session_detail(left_id)
            assert saved_left['session']['user_turns'] == left_tip + 1

            # Redo is available on the original after creating the left fork.
            # Its right fork must include the exact pair and exclude the left
            # fork's prompt. Neither branch inherits a tool grant.
            with fx.launch('--resume=' + sid, agent=None) as resumed:
                resumed.expect_idle(timeout=5)
                idle_command(resumed, fx, '/redo', 'Restored the undone turn.')
                assert fx.session_detail(sid) == original
                enable_profile(resumed, fx)  # The fork must discard a live source grant.
                idle_command(resumed, fx, '/fork', f'Forked through turn {right_tip}.')
                right = fx.session_detail('#3')
                right_id = right['session']['id']
                assert right_id not in (sid, left_id)
                assert right['messages'] == original['messages']
                turn(resumed, RIGHT, 'Restored receipt: ' + RECEIPT)
                assert LEFT not in json.dumps(fx.wait_request(initial_posts + 1)['input'])
                send(resumed, '/quit')
            assert resumed.code == 0 and fx.posts == initial_posts + 2
            assert not [(name, mask) for name, mask in events() if name in watched]

            # Restart the descendant too: retention should not depend on a
            # surviving live editor. Only a separate grant exposes the tool,
            # and the replacement still waits for the actual user decision.
            with fx.launch('--resume=' + right_id, agent=None) as restarted:
                restarted.expect_idle(timeout=5)
                assert fx.posts == initial_posts + 2 and 'Allow edit_file?' not in restarted.screen()
                enable_profile(restarted, fx)
                send(restarted, COLD)
                edit_approval(restarted, 'Marker set aside', initial_posts + 3)
                assert marker.stat().st_ino == inode
                restarted.send(b'n')
                restarted.expect(COLD_REPLY, timeout=6)
                restarted.expect_idle(timeout=4)
                send(restarted, '/quit')
            assert restarted.code == 0 and fx.posts == initial_posts + 4
            assert not [(name, mask) for name, mask in events() if name in watched]
            assert marker.stat().st_ino == inode and marker.read_text(encoding='utf-8') == reviewed + '\n'
            assert fx.session_detail(sid) == original and fx.session_detail(left_id) == saved_left
            assert fx.session_detail(right_id)['session']['user_turns'] == right_tip + 2


if __name__ == '__main__':
    branch_journey(require_binary(sys.argv))
    print('OK: compacted undo cursor survives restart, forks isolate matched read/edit pairs, '
          'source intact, one atomic edit and separate consent for a new action')
