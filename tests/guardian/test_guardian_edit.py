#!/usr/bin/env python3
"""Check that Guardian gates a real edit of the exact reviewed file."""

import json

from guardian_fixture import ALLOW, DENY, Guard


def test_edit():
    args = {'path': 'out.txt', 'old_text': 'pear', 'new_text': 'plum'}
    for verdict, expected in ((ALLOW, b'plum'), (DENY, b'pear')):
        with Guard(calls=[('edit_file', args)], verdicts=[verdict], tools='edit_file') as g:
            target = g.root / 'out.txt'
            target.write_bytes(b'pear')
            result = g.run(prompt='Please replace pear with plum in out.txt.')
            assert result.returncode == 0, (result.stdout, result.stderr)
            assert 'FINISHED' in result.stdout, result.stdout
            assert target.read_bytes() == expected, verdict

            review, = g.reviews
            contents = '\n'.join(m['content'] for m in review['messages']
                                 if isinstance(m.get('content'), str))
            _, start, action = contents.partition('>>> APPROVAL REQUEST START')
            action, end, _ = action.partition('>>> APPROVAL REQUEST END')
            assert start and end, contents
            evidence = json.loads(action[action.index('{'):])
            assert evidence['tool'] == 'edit_file', evidence
            assert (g.root / evidence['path']).resolve() == target.resolve(), evidence

            messages = g.main[-1]['messages']
            call, = [c for m in messages for c in m.get('tool_calls') or []]
            assert call['function']['name'] == 'edit_file', call
            assert json.loads(call['function']['arguments']) == args, call
            receipt, = [m['content'] for m in messages if m['role'] == 'tool'
                        and m.get('tool_call_id') == call['id']]
            if verdict == ALLOW:
                assert receipt == f'Edited {target.resolve()}: replaced 1 lines with 1 lines.', receipt
            else:
                assert 'denied' in receipt.lower(), receipt


if __name__ == '__main__':
    test_edit()
    print('OK: Guardian allows or denies the reviewed edit_file action')
