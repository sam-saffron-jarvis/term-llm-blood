#!/usr/bin/env python3
"""A Guardian denial must resume the same named tool turn without applying a write."""

import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from scoped_effort_parity import verify_copy
from opencode_fixture import OC, answer, rcall, resp
from test_model_switch_guardian import Chat, START, VERDICT
import test_scoped_controls as scoped


def check(binary):
    key = 'approved-scope'
    with OC(binary) as f, scoped.Catalog().listen() as public:
        verify_copy(f, binary)
        f.env.update(PATH=str(f.binary.parent), TERM='xterm-256color',
                     OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata')
        public.body = public.metadata()
        scoped.configure(f, guardian=True)
        yaml = f.config.read_text(encoding='utf-8').replace('opencode-go', key)
        f.config.write_text(yaml.replace('type: ' + key, 'type: opencode-go'), encoding='utf-8')
        provider, = f.discovery['providers']
        provider['id'] = key
        provider['routes'][0]['name'] = key
        f.catalog = {'data': [{'id': scoped.MODEL}]}
        target = f.root / 'guarded.txt'
        target.write_text('unchanged\n', encoding='utf-8')
        before = target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes()
        proposal = rcall('write_file', {'path': target.name, 'content': 'unapproved'}, scoped.CALL_ID)
        sentinel = scoped.prepare(f, public, [proposal, answer(json.dumps(VERDICT)), resp(scoped.REPLY)])
        args = [str(f.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'write_file',
                '--approval', 'auto', '-p', f'{key}:{scoped.MODEL}']
        with Chat(args, f.env, f.root) as chat:
            chat.expect('Type a message', idle_model=scoped.MODEL, timeout=5)
            chat.send(scoped.PROMPT)
            chat.expect(scoped.REPLY, idle_model=scoped.MODEL, timeout=8)
            chat.quit()
            assert not any(value.encode() in chat.output for value in (f.token, scoped.REVIEWER_KEY, scoped.DIRECT_KEY))
        scoped.trace(f, public, (scoped.DISCOVER, scoped.SCOPED, scoped.INFER, scoped.REVIEW, scoped.INFER),
                     metadata=True)
        assert f.turns == [sentinel]
        assert before == (target.stat().st_ino, target.stat().st_mtime_ns, target.read_bytes())
        reviewer, resumed = [post['body'] for post in f.posts[1:]]
        assert reviewer['model'] == scoped.REVIEWER_MODEL and not reviewer.get('tools')
        assert START in json.dumps(reviewer['messages']) and START not in json.dumps(resumed['input'])
        receipt, = [item for item in resumed['input'] if item.get('type') == 'function_call_output']
        assert receipt['call_id'] == scoped.CALL_ID
        assert receipt['output'].startswith('Error [PERMISSION_DENIED]: guardian denied this action:'), receipt
        verify_copy(f, binary)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('PASS: Guardian denial preserves the named turn and its scoped credential without applying the write')
