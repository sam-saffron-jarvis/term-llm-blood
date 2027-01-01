#!/usr/bin/env python3
"""Measure native chat compaction on actual loopback Responses request bodies."""

import json
import secrets
import sys

from continuity_fixture import (ContinuityFixture, DEVELOPER, MODEL, SYSTEM, calls, enable_continuity,
                         enable_profile, last_user, replay, require_binary, send, wire_route)


GOAL = 'Prepare the Alder Fen seasonal handoff for the incoming field team.'
SECTIONS = (
    ('ridge trail', 'boardwalk fasteners', 'fallen limbs', 'the timber ramp'),
    ('lower meadow', 'flood gauge', 'late-season mowing', 'the southern fence'),
    ('reed flats', 'bird survey', 'boat access', 'the west shoreline'),
    ('maintenance yard', 'gravel delivery', 'drainage ditch', 'the storage shed'),
    ('north pasture', 'cattle crossing', 'surface ruts', 'the farm track'),
    ('outer pond', 'spillway clearing', 'water clarity', 'the overflow channel'),
    ('visitor loop', 'route arrows', 'standing water', 'the first trail junction'),
    ('island overlook', 'guardrail bolts', 'weed removal', 'the viewing bench'),
    ('riverside hide', 'shutter paint', 'winter access', 'the entrance platform'),
    ('old orchard', 'tree supports', 'public access', 'the brick path'),
    ('east hedgerow', 'replacement plants', 'tractor clearance', 'the boundary lane'),
    ('mill crossing', 'bridge deck', 'seasonal signage', 'the western abutment'),
    ('willow path', 'footing checks', 'storm debris', 'the junction shelter'),
    ('gravel beach', 'bank erosion', 'visitor counts', 'the wading approach'),
    ('lower inlet', 'depth survey', 'seedling cover', 'the footpath spur'),
    ('upper basin', 'irrigation timing', 'equipment return', 'the pump platform'),
)
GUIDANCE = 'Hibernaculum > Ponds > Closure: retain "gate status" over the seasonal backlog.'
FOCUSED_DETAIL = 'Hibernaculum gate latches from the inside.'
READ = ('alder-gate-observation', 'read_file', {'path': 'gate-observation.txt'})
READ_PROMPT = 'Read gate-observation.txt for the exact gate observation; do not restate the reading yet.'
READ_REPLY = 'The gate observation is ready for the handoff.'
RECENT = (
    ('Use a two-column handoff for gate status and source.', 'Two columns: gate status and source.'),
    ('Keep café access out of the closure section.', 'Café access stays outside the closure section.'),
)
PROBE = 'Checkpoint the closure entry without printing the gate observation.'
PROBE_REPLIES = ('Full-context checkpoint complete.', 'Compacted checkpoint complete.')
FOLLOWUP = 'Now report the precise saved gate observation, without rereading the file.'


def old_turn(index, sector, job, risk, location):
    field_note = f' Survey addendum: {FOCUSED_DETAIL}' if index == 3 else ''
    return (
        f'For section A{index:02}, audit the {sector} entry in the older field log. '
        f'The team listed {job} as planned, a separate concern about {risk}, and a site walk '
        f'around {location}. Which facts belong in a provisional work list and which should '
        'stay out of the public notice pending a fresh inspection? Keep responsibilities, '
        'evidence quality, and the fallback route separate. Do not invent dates or mark the area closed.',
        f'For the {sector}, put {job} on the provisional work list as planned rather than complete. '
        f'Have the incoming duty lead review {risk} independently and verify the field observation '
        f'at {location}. A walk around that location is not an inspection sign-off. Until the lead '
        'checks it, do not promise safe passage or include a closure date in the public notice. '
        'If the usual approach remains doubtful, refer the lead to the mapped fallback, but keep that '
        'routing decision distinct from the maintenance task. Record reporter, location, and inspection '
        f'status in separate columns so the audit trail is clear.{field_note}\n\nSection A{index:02} drafted.',
    )


def typed_turn(tty, prompt, shown):
    # A real bracketed paste exercises native input without racing hundreds of
    # individual character edits. Slash commands/approvals are typed separately.
    tty.send(b'\x1b[200~' + prompt.encode('utf-8') + b'\x1b[201~\r')
    tty.expect(shown, timeout=4)
    tty.expect_idle(timeout=3)


def text_entries(body):
    return [(row['role'], row.get('content')) for row in body['input'] if 'role' in row]


def gate_output(body):
    output = replay(body, READ)
    matches = [(i, row['type']) for i, row in enumerate(body['input']) if row.get('call_id') == READ[0]]
    (call, call_type), (result, result_type) = matches
    assert (call_type, result_type, result - call) == ('function_call', 'function_call_output', 1), matches
    return output


def verify_context(body, before, observation, *, previous_probe):
    assert body['model'] == before['model']
    assert body.get('reasoning', {}).get('effort') == before.get('reasoning', {}).get('effort')
    assert gate_output(body) == gate_output(before)
    assert observation in gate_output(body)
    entries = text_entries(body)
    start = entries.index(('user', RECENT[0][0]))
    prefix = [body.get('instructions', '')] + [text for _, text in entries[:start] if isinstance(text, str)]
    intervening = '\n'.join(prefix)
    assert all(marker in intervening for marker in (SYSTEM, DEVELOPER, GUIDANCE, GOAL, FOCUSED_DETAIL)), \
        'lost trusted instructions, initial goal or focused older detail'
    assert intervening.index(SYSTEM) < intervening.index(DEVELOPER) < intervening.index(GUIDANCE), \
        'guidance reordered trusted instructions'
    assert [entry for entry in entries if entry[0] == 'developer'] == [
        entry for entry in text_entries(before) if entry[0] == 'developer'
    ], 'trusted instruction messages changed during compaction or rebind'
    assert sum(GUIDANCE in str(text) for _, text in entries[start:]) == 0, 'guidance was treated as a new chat turn'
    assert ('user', old_turn(1, *SECTIONS[0])[0]) not in entries, 'old exchange still present verbatim'
    expected = [entry for q, a in (*RECENT, (READ_PROMPT, READ_REPLY), (PROBE, PROBE_REPLIES[0]))
                for entry in (('user', q), ('assistant', a))]
    if previous_probe:
        expected.extend((('user', PROBE), ('assistant', PROBE_REPLIES[1]), ('user', FOLLOWUP)))
    else:
        expected.append(('user', PROBE))
    assert entries[start:] == expected, ('recent exchanges changed or reordered', len(entries[start:]))


def check(binary):
    observation = 'North gate gauge: ' + ' / '.join(str(100 + secrets.randbelow(900)) for _ in range(4))
    old = [old_turn(i, *section) for i, section in enumerate(SECTIONS, 1)]
    text_plan = [(GOAL, 'Seasonal handoff scope set.'), *old, *RECENT,
                 (READ_PROMPT, None), (READ_PROMPT, READ_REPLY),
                 (PROBE, PROBE_REPLIES[0]), (PROBE, PROBE_REPLIES[1]), (FOLLOWUP, None)]
    baseline, compacted, reopened = range(len(text_plan) - 3, len(text_plan))

    def peer(body, index):
        expected, reply = text_plan[index]
        wire_route(body, MODEL)
        assert last_user(body) == expected, ('unexpected prompt', index)
        if index == baseline - 2:
            assert observation not in json.dumps(body), 'evidence reached provider before tool execution'
            return calls(READ)
        if index == baseline - 1:
            assert observation in gate_output(body), 'native file read did not complete'
        if index == reopened:
            # Derive the answer from this HTTP body's tool output, not from a
            # canned answer, chat text, environment, or the workspace file.
            (observed,) = [line.split('North gate gauge: ', 1)[1] for line in gate_output(body).splitlines()
                           if 'North gate gauge: ' in line]
            return 'Restored gauge: ' + observed
        return reply

    with ContinuityFixture(binary, peer, enabled=('read_file',)) as fx:
        evidence = fx.cwd / READ[2]['path']
        evidence.write_text(observation + '\n', encoding='utf-8')
        with fx.launch() as tty:
            enable_profile(tty, fx)
            enable_continuity(tty, fx)
            assert not fx.requests, 'consent made an inference request'
            for index, (prompt, answer) in enumerate(text_plan[:baseline - 2]):
                marker = f'Section A{index:02} drafted.' if 1 <= index <= len(old) else answer
                typed_turn(tty, prompt, marker)
            typed_turn(tty, READ_PROMPT, READ_REPLY)
            evidence.unlink()
            typed_turn(tty, PROBE, PROBE_REPLIES[0])
            before = fx.wait_request(baseline)
            assert all(('user', q) in text_entries(before) for q, _ in old), 'full baseline did not carry old turns'
            assert GUIDANCE not in json.dumps(before)
            send(tty, '/compact ' + GUIDANCE)
            tty.expect('Compacted working context', timeout=4)
            tty.expect_idle(timeout=4)
            assert len(fx.requests) == compacted, 'local compaction contacted the provider'
            typed_turn(tty, PROBE, PROBE_REPLIES[1])
            after = fx.wait_request(compacted)
            verify_context(after, before, observation, previous_probe=False)
            send(tty, '/quit')

        session_id = fx.session_id()
        with fx.launch('--resume=' + session_id, agent=None) as tty:
            tty.expect_idle(timeout=4)
            assert len(fx.requests) == reopened, 'resume initiated inference or replay'
            typed_turn(tty, FOLLOWUP, observation.replace('North gate gauge:', 'Restored gauge:'))
            resumed = fx.wait_request(reopened)
            verify_context(resumed, before, observation, previous_probe=True)
            assert 'read_file' not in {row.get('name') for row in resumed.get('tools', [])}, 'restored an old capability grant'
            send(tty, '/quit')

        assert len(fx.requests) == reopened + 1
        sizes = [fx.request_bytes[i] for i in (baseline, compacted, reopened)]
        full, short, restored = sizes
        assert all(0 < n < full * 0.70 for n in (short, restored)), ('less than 30% reduction', sizes)
        print(f'OK: actual Responses POST bytes {full:,} → {short:,} ({1-short/full:.1%} smaller) → '
              f'{restored:,} after restart; {len(old)} older exchanges, exact recent context and one paired native receipt')


if __name__ == '__main__':
    check(require_binary(sys.argv))
