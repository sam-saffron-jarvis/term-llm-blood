#!/usr/bin/env python3
"""Declared memory compatibility via real PTY and a synthetic transactional store."""

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent

from chat_session_fixture import OfflineChat
from profile_tools_fixture import (AGENT, INSPECT_ARGS, MEMORY_TOOLS, RECALL_ARGS,
                         RECALL_RECEIPT, RECALL_RESULT, STARTUP_PROMPT,
                         declarations, install, put)
from test_profile_tools_journey import approve, schemas, tool_result


PATH = INSPECT_ARGS['path']
OLD, NEW = 'Synthetic first exhibit note.', 'Synthetic revised exhibit note.'
OLD_SHA = hashlib.sha256(OLD.encode()).hexdigest()
NEW_SHA = hashlib.sha256(NEW.encode()).hexdigest()
CREATE = {'action': 'create', 'path': PATH, 'content': OLD}
UPDATE = {'action': 'update', 'path': PATH, 'content': NEW, 'expected_sha256': OLD_SHA}
WRITE = 'memory_write'
READ_ANSWER = 'The isolated exhibit note is ready.'
ANSWER = 'The isolated exhibit memory check finished.'


def install_memory(peer, root):
    bundle = install(peer, root, enabled=('read_file',))
    custom = declarations()[:2] + [dict(
        name=WRITE, description='Create or replace a synthetic memory fragment.',
        script='scripts/memory_write.py', call='json', timeout_seconds=15,
        env={'MEMORY_AGENT': AGENT}, input={
            'type': 'object', 'additionalProperties': False,
            'required': ['action', 'path', 'content'],
            'properties': {'action': {'type': 'string', 'enum': ['create', 'update']},
                           'path': {'type': 'string'}, 'content': {'type': 'string'},
                           'expected_sha256': {'type': 'string'}},
        },
    )]
    put(bundle / 'agent.yaml', f'''\
name: {AGENT}
description: Synthetic installed memory profile
max_turns: 32
tools:
  enabled: [read_file]
  custom: {json.dumps(custom)}
''')
    db = peer.home / 'synthetic-fragments.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('CREATE TABLE fragments(path TEXT PRIMARY KEY, content TEXT, sha256 TEXT);'
                           'CREATE TABLE invocations(args TEXT);')
    common = dedent(f'''\
        import hashlib, json, os, sqlite3, sys
        from pathlib import Path

        assert os.environ['MEMORY_AGENT'] == {AGENT!r}
        assert Path.home() == Path({str(peer.home)!r})
        assert 'AMBIENT_SECRET' not in os.environ and 'HTTP_PROXY' not in os.environ
        raw = sys.stdin.read()
        args = json.loads(raw)
        db = sqlite3.connect(Path.home() / 'synthetic-fragments.db')
        path = args['path']
    ''')
    put(bundle / 'scripts' / 'memory_inspect.py', common + dedent('''\
        content, sha = db.execute('SELECT content, sha256 FROM fragments WHERE path=?', (path,)).fetchone()
        print(json.dumps(dict(ok=True, path=path, content=content, sha256=sha)))
    '''))
    write = bundle / 'scripts' / 'memory_write.py'
    put(write, common + dedent('''\
        content = args['content']
        sha = hashlib.sha256(content.encode()).hexdigest()
        # The installed adapter owns the atomic CAS. Even its log entry is
        # written in the same transaction as the conditional operation.
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO invocations VALUES (?)', (raw,))
            if args['action'] == 'create':
                assert 'expected_sha256' not in args
                row = db.execute('INSERT OR IGNORE INTO fragments VALUES (?, ?, ?)', (path, content, sha))
            elif args['action'] == 'update':
                row = db.execute('UPDATE fragments SET content=?, sha256=? WHERE path=? AND sha256=?',
                                 (content, sha, path, args['expected_sha256']))
            else:
                raise AssertionError('unexpected operation')
            result = dict(ok=True, path=path, sha256=sha) if row.rowcount == 1 else dict(ok=False, error='conflict')
        print(json.dumps(result))
    '''))
    write.chmod(0o700)
    return db, custom[-1]['input']


def snapshot(db):
    with sqlite3.connect(db) as conn:
        rows = conn.execute('SELECT path, content, sha256 FROM fragments ORDER BY path').fetchall()
        invocations = [json.loads(raw) for (raw,) in conn.execute('SELECT args FROM invocations ORDER BY rowid')]
    return rows, invocations


def write_preview(tty, args):
    screen = tty.screen()
    assert 'Arguments:' in screen and 'Script: scripts/memory_write.py' in screen, screen
    assert 'SHA-256:' in screen, screen
    previews = [line[2:] for line in screen.splitlines() if line.startswith('| {')]
    assert len(previews) == 1 and json.loads(previews[0]) == args, screen
    return previews[0]


def check(binary, root):
    with OfflineChat(binary, root, rows=44, cols=240) as peer:
        db, write_schema = install_memory(peer, root)
        missing = {key: value for key, value in UPDATE.items() if key != 'expected_sha256'}
        stale = dict(UPDATE, content='Stale update must not be stored.')
        steps = [
            ('memory_recall', RECALL_ARGS, 'y', 'recent beacon'),
            (WRITE, CREATE, 'n', OLD),
            (WRITE, CREATE, 'y', OLD),
            ('memory_inspect', INSPECT_ARGS, 'y', PATH),
            (WRITE, missing, None, None),
            (WRITE, dict(UPDATE, expected_sha256='not-a-sha'), None, None),
            (WRITE, dict(CREATE, path='fragments/../outside.md'), None, None),
            (WRITE, dict(CREATE, expected_sha256=OLD_SHA), None, None),
            (WRITE, UPDATE, 'y', OLD_SHA),
            (WRITE, stale, 'y', OLD_SHA),
            (WRITE, CREATE, 'y', OLD),
        ]
        turns = [
            ('Check the synthetic exhibit memory.', steps[:4], READ_ANSWER),
            ('Test revision conflicts on the isolated exhibit note.', steps[4:], ANSWER),
        ]
        for _, calls, answer in turns:
            for name, args, _, _ in calls:
                peer.tool(name, args)
            peer.reply(answer)

        with peer.launch('@' + AGENT) as tty:
            tty.expect(STARTUP_PROMPT, timeout=5)
            assert WRITE not in tty.screen()
            tty.send(b'n')
            tty.expect_idle(timeout=5)
            tty.send(b'/profile on\r')
            tty.expect('Enable installed profile for this chat?', timeout=5)
            assert not peer.requests and snapshot(db) == ([], [])
            tty.send(b'y')
            tty.expect('Installed profile enabled for this chat.', timeout=5)
            tty.expect_idle(timeout=5)
            assert not peer.requests and snapshot(db) == ([], [])

            index = 0
            receipts = []
            approved_previews = []
            for prompt, calls, answer in turns:
                tty.send((prompt + '\r').encode())
                previous = peer.wait_request(index, timeout=5)
                roster = schemas(previous)
                assert set(roster) == {'read_file', WRITE, *MEMORY_TOOLS}, roster
                assert roster[WRITE] == write_schema, roster[WRITE]
                wire = json.dumps(previous)
                assert 'MEMORY_AGENT' not in wire and 'scripts/memory_write.py' not in wire
                for name, args, decision, canary in calls:
                    before = snapshot(db)
                    if decision == 'y':
                        def pending():
                            assert snapshot(db) == before
                            if name == WRITE:
                                approved_previews.append(write_preview(tty, args))
                        approve(tty, peer, index, name, canary, pending)
                    elif decision == 'n':
                        tty.expect('Allow memory_write?', timeout=5)
                        write_preview(tty, args)
                        assert snapshot(db) == before
                        tty.send(b'n')
                    after = peer.wait_request(index + 1, timeout=5)
                    assert schemas(after) == roster
                    receipts.append(tool_result(previous, after, index, name, args))
                    if decision != 'y':
                        assert snapshot(db) == before
                    previous = after
                    index += 1
                tty.expect(answer, timeout=5)
                tty.expect_idle(timeout=5)
                index += 1
            # Four validation errors, one successful revision, then the stale
            # update and duplicate create rejected by the installed adapter.
            screen = tty.screen()
            writes = [row for row in screen.splitlines() if '● memory_write' in row]
            assert len(writes) >= 7, writes
            assert ['· failed' in row for row in writes[-7:]] == [True] * 4 + [False, True, True], writes
            tty.send(b'\x0f')
            tty.expect('Inspector', timeout=5)
            tty.send(b'\x05G')
            tty.expect('Tool Trace', timeout=5)
            tty.expect('memory_write | Status:', timeout=5)
            inspector = tty.screen()
            statuses = [row.split('memory_write | Status: ')[1].split()[0]
                        for row in inspector.splitlines() if 'memory_write | Status: ' in row]
            assert statuses[-7:] == ['failed'] * 4 + ['ok', 'failed', 'failed'], statuses
            for private in (PATH, OLD, NEW, OLD_SHA, NEW_SHA, stale['content'], '"error"', 'expected_sha256'):
                assert private not in screen and private not in inspector, private
            tty.send(b'\x1b')
            tty.expect_idle(timeout=5)
            tty.send(b'/quit\r')

        assert json.loads(receipts[0]) == RECALL_RESULT
        assert json.loads((peer.home / RECALL_RECEIPT).read_text(encoding='utf-8')) == RECALL_ARGS
        assert 'denied' in receipts[1].lower(), receipts[1]
        assert json.loads(receipts[2]) == {'ok': True, 'path': PATH, 'sha256': OLD_SHA}
        assert json.loads(receipts[3]) == {'ok': True, 'path': PATH, 'content': OLD, 'sha256': OLD_SHA}
        for receipt in receipts[4:8]:
            assert 'invalid' in receipt.lower(), receipt
        assert json.loads(receipts[8]) == {'ok': True, 'path': PATH, 'sha256': NEW_SHA}
        assert all(json.loads(receipt) == {'ok': False, 'error': 'conflict'} for receipt in receipts[9:])
        accepted = [CREATE, UPDATE, stale, CREATE]
        assert snapshot(db) == ([(PATH, NEW, NEW_SHA)], accepted)
        with sqlite3.connect(db) as conn:
            raw = [item for (item,) in conn.execute('SELECT args FROM invocations ORDER BY rowid')]
        assert raw == approved_previews, raw


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_installed_tools_memory.py /absolute/path/to/term-llm')
    with TemporaryDirectory(prefix='memory-', dir=Path(__file__).resolve().parents[2]) as temporary:
        check(Path(sys.argv[1]), Path(temporary))
    print('OK: legacy memory reads plus individually approved create and SHA-guarded update; stale and duplicate writes conflict')
