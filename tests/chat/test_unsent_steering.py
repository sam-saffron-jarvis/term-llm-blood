"""The Go Stop barrier parks FIFO guidance; /unsent restores without sending."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat
from session_inspect_fixture import IDS, create_v87


with Chat(['--no-session', '--tools', 'read_file'], [['working'] * 60, ['new answer']], cols=110) as chat:
    chat.send('first question\r')
    chat.expect('working')
    chat.send('first guidance\rsecond guidance\r')
    chat.expect('second guidance (will incorporate)')
    chat.send('/stop\r')
    chat.expect('Stopped. Use /unsent to recover queued guidance.')
    chat.send('/unsent\r')
    chat.expect('Unsent guidance')
    chat.expect('1. first guidance')
    chat.expect('2. second guidance')
    chat.send('\x1b')
    chat.expect_idle()
    chat.send('/unsent 2\r')
    chat.expect('Restored as a draft; press Enter to send it.')
    chat.read(.15)
    assert len(chat.requests) == 1, chat.requests
    chat.send('\r')
    chat.expect('new answer')
    chat.expect_idle()
    assert len(chat.requests) == 2, chat.requests
    assert chat.requests[1]['messages'][-1]['content'] == 'second guidance', chat.requests
    assert sum(m['content'] == 'second guidance' for m in chat.requests[1]['messages']) == 1, chat.requests
    chat.send('/unsent\r')
    chat.expect('1. first guidance')
    chat.send('\x1b')
    chat.expect_idle()
    chat.send('/unsent 2\r')
    chat.expect('Use /unsent to list queued guidance')
    assert len(chat.requests) == 2, chat.requests
    assert chat.quit() == 0


# A split bracketed paste owned by the stream must not be mistaken for Esc,
# and the embedded newline must never submit the draft.
with Chat(['--no-session'], [['progress'] * 15, ['second answer']], cols=110) as chat:
    chat.send('stream question\r')
    chat.expect('progress')
    chat.send(b'\x1b[20')
    chat.read(.1)
    chat.send(b'0~one line\r\ntwo lines\x1b[201~')
    chat.expect('one line')
    chat.expect('two lines')
    chat.expect_idle()
    assert len(chat.requests) == 1, chat.requests
    chat.send('\r')
    chat.expect('second answer')
    assert chat.requests[1]['messages'][-1]['content'] == 'one line\ntwo lines', chat.requests
    chat.expect_idle()
    assert chat.quit() == 0

# Saved Stop is durable even when the first request never produced an answer;
# the same session is resumable and restoring removes exactly the claimed row.
with Chat(['--session-db', 'session.sqlite'], [['working'] * 40], cols=110) as first:
    first.send('interrupted question\r')
    first.expect('working')
    first.send('durable guidance\r')
    first.expect('durable guidance (will incorporate)')
    first.send('/stop\r')
    first.expect('Stopped. Use /unsent to recover queued guidance.')
    db = first.root / 'session.sqlite'
    assert db.is_file()
    assert first.quit() == 0
    with Chat(['--session-db', str(db), '--resume=1'], [['durable answer']], cols=110) as second:
        second.send('/unsent\r')
        second.expect('1. durable guidance')
        second.send('\x1b')
        second.expect_idle()
        second.send('/unsent 1\r')
        second.expect('Restored as a draft; press Enter to send it.')
        assert second.requests == [], second.requests
        second.send('\r')
        second.expect('durable answer')
        second.expect_idle()
        assert [r['messages'][-1]['content'] for r in second.requests] == ['durable guidance']
        second.send('/unsent\r')
        second.expect('No unsent guidance.')
        assert second.quit() == 0

# A Ctrl+C with guidance stops rather than rushing. A later /unsent restore
# while another provider reply is live must not enter that reply's FIFO.
with Chat(['--session-db', 'live.sqlite'],
          [['first stream'] * 25, ['second stream'] * 25, ['reviewed answer']], cols=110) as chat:
    chat.send('first request\r')
    chat.expect('first stream')
    chat.send('park via ctrl-c\r')
    chat.expect('park via ctrl-c (will incorporate)')
    chat.send('\x03')
    chat.expect('Stopped. Use /unsent to recover queued guidance.')
    chat.send('second request\r')
    chat.expect('second stream')
    chat.send('/unsent 1\r')
    chat.expect('Restored as a draft; press Enter to send it.')
    # Let the current reply finish without implicitly submitting the restore.
    chat.read(1.8)
    assert len(chat.requests) == 2, chat.requests
    chat.send('\r')
    chat.expect('reviewed answer')
    assert [r['messages'][-1]['content'] for r in chat.requests] == [
        'first request', 'second request', 'park via ctrl-c',
    ]
    chat.expect_idle()
    assert chat.quit() == 0

# Go schema interoperability: restore the exact text row, never consume an
# attachment the Blood composer cannot restore or another session's row.
with TemporaryDirectory(prefix='go-unsent-') as temp:
    db = Path(temp).resolve() / 'session.sqlite'
    create_v87(db)
    with closing(sqlite3.connect(db)) as native, native:
        for number in (1, 2):
            native.execute('INSERT INTO sessions(id,number,provider,provider_key,model,mode) VALUES(?,?,?,?,?,?)',
                           (IDS[number], number, 'ollama', 'ollama', 'fixture', 'chat'))
        for sid, key, seq, text, parts, attachment in (
            (IDS[1], 'go-text', 1, 'Go text guidance', [{'Type': 'text', 'Text': 'Go text guidance'}], ''),
            (IDS[1], 'go-image', 2, 'Go image guidance', [{'Type': 'image'}], '1 image'),
            (IDS[2], 'go-other', 1, 'Other session private note', [{'Type': 'text', 'Text': 'Other session private note'}], ''),
        ):
            native.execute('''INSERT INTO session_pending_steering
                (session_id,id,acceptance_sequence,display_text,message,attachment_summary,origin,owner_kind)
                VALUES (?,?,?,?,?,?,'user','unsent')''',
                (sid, key, seq, text, json.dumps({'Role': 'user', 'Parts': parts}), attachment))
    with Chat(['--session-db', str(db), '--resume=1'], cols=110) as chat:
        chat.send('/unsent 2\r')
        chat.expect('it remains unsent.')
        chat.send('/unsent 1\r')
        chat.expect('Restored as a draft; press Enter to send it.')
        assert 'Other session private note' not in chat.text
        assert chat.requests == []
        chat.send('\x1b')
        chat.read(.15)
        assert chat.quit() == 0
    with closing(sqlite3.connect(db)) as native:
        assert native.execute('SELECT id FROM session_pending_steering ORDER BY id').fetchall() == [
            ('go-image',), ('go-other',),
        ]

print('OK: Stop parks guidance, restores one draft without sending, and preserves split streaming paste')
