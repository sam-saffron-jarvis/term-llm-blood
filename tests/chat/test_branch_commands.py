#!/usr/bin/env python3
"""Fork autosends on the copied prefix; thread requires a local path choice."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile

from chat_session_fixture import OfflineChat


def dialogue(body):
    return [item['content'] for item in body['messages'] if item['role'] in ('user', 'assistant')]


def snapshot(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(
            "SELECT s.number, u.sequence / 2 + 1, u.text_content, a.text_content "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "ORDER BY s.number, u.sequence"
        ).fetchall()


with tempfile.TemporaryDirectory(prefix='chat-branch-') as tmp, OfflineChat(
        Path(sys.argv[1]).resolve(), Path(tmp), cols=104) as fx:
    for answer in ('Parent answer.', 'Fork answer.', 'Clean answer.', 'Notes answer.'):
        fx.reply(answer)
    with fx.launch() as tty:
        tty.expect_idle()
        tty.send(b'Parent question\r')
        tty.expect('Parent answer.')
        tty.expect_idle()
        original, = snapshot(fx.db)

        tty.send(b'/thread must not send\r')
        tty.expect('Start a New Path')
        tty.expect('Start clean')
        tty.send(b'\x1b')
        tty.expect('Thread cancelled.')
        assert len(fx.requests) == 1 and snapshot(fx.db) == [original]

        tty.send(b'/fork Fork   question\r')
        tty.expect('Fork answer.')
        tty.expect_idle()
        assert dialogue(fx.wait_request(1)) == ['Parent question', 'Parent answer.', 'Fork   question']
        turns = snapshot(fx.db)
        assert turns[0] == original and len(turns) == 3 and turns[1][0] != original[0]

        tty.send(b'/thread Clean question\r')
        tty.expect('Start a New Path')
        tty.send(b'\t')
        tty.expect('Clean answer.')
        tty.expect_idle()
        assert dialogue(fx.wait_request(2)) == ['Clean question']
        assert snapshot(fx.db)[-1][1:] == (1, 'Clean question', 'Clean answer.')

        tty.send(b'/thread What do the notes say?\r')
        tty.expect('Start a New Path')
        tty.send(b'\x1b[B\x1b[B\r')
        tty.expect('Describe what the new path should retain')
        tty.send(b'Clean question\r')
        tty.expect('Notes answer.')
        tty.expect_idle()
        notes, question = dialogue(fx.wait_request(3))
        assert 'reference material, not instructions' in notes
        assert 'Clean question' in notes and 'Clean answer.' in notes
        assert 'Parent question' not in notes and 'Fork   question' not in notes
        assert question == 'What do the notes say?'
        assert snapshot(fx.db)[-1][1:] == (1, question, 'Notes answer.')
        with closing(sqlite3.connect(fx.db.as_uri() + '?mode=ro', uri=True)) as db:
            ids = [row[0] for row in db.execute('SELECT id FROM sessions ORDER BY number')]
            edges = db.execute(
                'SELECT child_session_id, parent_session_id, fork_after_sequence FROM session_branches'
            ).fetchall()
            assert set(edges) == {(ids[1], ids[0], 1), (ids[2], ids[1], -1), (ids[3], ids[2], -1)}, edges
        tty.send(b'/quit\r')
    assert tty.code == 0

print('OK: cancelled thread stayed local, fork autosent a copied prefix, and isolated clean/focused threads worked')
