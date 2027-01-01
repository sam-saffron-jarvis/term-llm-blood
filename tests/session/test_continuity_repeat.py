#!/usr/bin/env python3
"""Two real compactions must preserve the selected fact through a cold restart."""

import secrets
import sys

from continuity_fixture import (ContinuityFixture, MODEL, SYSTEM, enable_continuity, last_user,
                         require_binary, send, wire_route)
from test_continuity_compact import text_entries, typed_turn


def summary(body):
    wire_route(body, MODEL)
    entries = text_entries(body)
    assert entries[0][0] == 'developer' and SYSTEM in entries[0][1]
    role, note = entries[1]
    assert role == 'user' and note.startswith('[Context Compaction]\n')
    assert len(note.encode()) < 4300
    return note


def repeat(binary, *, goal_only=False, late_focus=False):
    goal = 'Prepare a moth habitat map for the northern meadow.'
    guidance = ('Hibernaculum then Boardwalk over roads. Retain inspection findings. '
                'Distinguish verified observations from tentative drafts, preserve the marker location, '
                'and keep the inspection record available to the next shift. Do not confuse a provisional '
                'access route with an occupied nesting site. Planning for next spring is separate from '
                'this winter field visit; report those decisions separately.')
    fact = 'Hibernaculum inspection marker ' + secrets.token_hex(8) + ' is on the west wall.'
    # Four verbose newly retired entries (one incidental match plus three
    # recent ones) exhaust the note if processed before the older evidence.
    prompt = ' Compare field reports against the survey log before publishing.' * 7
    answer = ' Do not interpret these notes as permission to visit the site.' * 18
    turns = [(goal, 'Map scope recorded.'), ('Review the shelter.' + prompt, fact + answer)]
    if goal_only:
        goal = 'Map the Hibernaculum before any other survey work.'
        fact = 'The brass tag ' + secrets.token_hex(8) + ' is on the west wall.'
        turns = [(goal, fact + answer), ('Review the shelter.' + prompt, 'Shelter access unknown.' + answer)]
    if late_focus:
        assert goal_only
        # Only the *question* contains the focus, well past its excerpt cap.
        # The answer must not depend on filler or on the focus appearing in it.
        opening = 'Map the northern meadow before surveying other habitats.'
        context = ' Review only the field log and annotate café access separately.'
        goal = opening + context * 15 + ' Record the Hibernaculum first.'
        assert goal.encode().index(b'Hibernaculum') > 950
        turns[0] = (goal, turns[0][1])
    turns += [(f'Check region {i}.' + prompt, f'Region {i}.' + answer) for i in range(6)]
    first = len(turns)
    turns += [('Boardwalk access review.' + prompt, 'Boardwalk maintenance planned.' + answer)]
    turns += [(f'Check parking area {i}.' + prompt, f'Parking area {i}.' + answer) for i in range(7)]
    second = len(turns)
    turns += [('Is the map ready?', 'Map prepared.'), ('Report the inspection marker.', 'Inspection verified.')]

    if goal_only:
        assert 'Hibernaculum' not in turns[0][1] and 'Hibernaculum' not in str(turns[1:])

    def peer(body, index):
        question, reply = turns[index]
        assert last_user(body) == question
        return reply + f' Turn {index} completed.'

    with ContinuityFixture(binary, peer) as fx:
        with fx.launch() as tty:
            enable_continuity(tty, fx)
            for index, (question, _) in enumerate(turns[:-1]):
                if index in (first, second):
                    send(tty, '/compact ' + guidance if index == first else '/compact')
                    tty.expect('Compacted working context', timeout=4)
                    tty.expect_idle(timeout=4)
                    assert fx.posts == index
                typed_turn(tty, question, f'Turn {index} completed.')
            send(tty, '/quit')
        with fx.launch('--resume=' + fx.session_id(), agent=None) as tty:
            tty.expect_idle(timeout=4)
            assert fx.posts == second + 1
            typed_turn(tty, turns[-1][0], f'Turn {second + 1} completed.')
            send(tty, '/quit')
        notes = [summary(fx.requests[i]) for i in (first, second, second + 1)]
        for phase, note in zip(('first', 'second', 'cold'), notes):
            expected_goal = opening if late_focus else goal
            assert all(note.count(x) == 1 for x in (expected_goal, guidance, fact)), (phase, 'lost or duplicated focus')
            if goal_only:
                assert note.count('Initial reply: ') == 1
                assert 'Initial reply: ' + fact in note, (phase, 'wrong initial reply association')
        if late_focus:
            for note in notes:
                initial, = (line.removeprefix('Initial request: ') for line in note.splitlines()
                            if line.startswith('Initial request: '))
                assert initial.startswith(opening) and initial.count('Hibernaculum') == 1
                assert len(initial.encode()) <= 640 and goal not in note
        assert notes[-1] == notes[-2]
        assert all(fx.request_bytes[i] < fx.request_bytes[i - 1] for i in (first, second))
        print('Late goal focus:' if late_focus else 'Goal-only focus:' if goal_only else 'Reply focus:',
              'OK: two compactions, retained guidance outranks competing evidence, exact unique fact on restart;',
              'POST bytes:', [fx.request_bytes[i] for i in (first-1, first, second-1, second, second+1)])


if __name__ == '__main__':
    binary = require_binary(sys.argv)
    repeat(binary)
    repeat(binary, goal_only=True)
    repeat(binary, goal_only=True, late_focus=True)
