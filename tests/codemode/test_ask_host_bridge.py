#!/usr/bin/env python3
"""Nested ask tools use normal approvals, including a denied write with no effect."""

import json

from ask_driver import Ask, tool
from cell_fixture import cell_receipt


CODE = '''
const result = await tools.write_file({path: "callback.txt", content: "fixture content"});
text(JSON.stringify([result.isError, result.timedOut]));
'''


def check():
    for approval in ('prompt', 'yolo'):
        with Ask(args=('--tools', 'spawn_script,write_file', '--approval', approval),
                 turns=[[tool('cell', 'spawn_script', json.dumps({'code': CODE}))], ['done']],
                 tty=approval == 'prompt', gap=0) as session:
            if approval == 'prompt':
                session.expect('Allow write_file?')
                assert not (session.root / 'callback.txt').exists()
                session.send('n')
            assert session.finish() == 0, (session.text, session.stderr)
            assert len(session.requests) == 2, session.requests
            receipt = cell_receipt(session.requests[1]['messages'][-1]['content'])
            assert receipt['status'] == 'completed', receipt
            path = session.root / 'callback.txt'
            if approval == 'prompt':
                assert '[true,false]' in receipt['output'] and not path.exists(), receipt
            else:
                assert '[false,false]' in receipt['output'] and path.read_text() == 'fixture content', receipt


if __name__ == '__main__':
    check()
