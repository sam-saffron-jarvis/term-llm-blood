"""Reload refreshes a live catalogue without throwing away chat state."""
import sqlite3

from chat_driver import Chat

with Chat(['--session-db', 'reload.db'], [['Before reload'], ['After reload'], ['After failed reload']], cols=108) as chat:
    config = chat.root / '.config' / 'term-llm' / 'config.yaml'
    original = config.read_text()
    db = chat.root / 'reload.db'

    chat.send('first durable turn\r')
    chat.expect('Before reload')
    chat.expect_idle()
    with sqlite3.connect(db) as conn:
        original_id, = conn.execute('SELECT id FROM blood_sessions').fetchone()

    # Reload the public provider index, but retain the open provider, launch
    # model/system and settled transcript until an explicit model command.
    config.write_text(original + '    allowed_models: [fixture, fixture-new]\n')
    chat.send('prompt after reload')
    chat.send(b'\x10')
    chat.expect('Commands')
    chat.send('reload\r')
    chat.expect('Reloaded configuration; session and draft kept')
    assert len(chat.requests) == 1
    chat.send('\r')
    chat.expect('After reload')
    chat.expect_idle()
    request = chat.requests[1]
    assert request['model'] == 'fixture', request
    assert [m['content'] for m in request['messages'] if m['role'] == 'user'] == [
        'first durable turn', 'prompt after reload'
    ], request
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT id FROM blood_sessions').fetchall() == [(original_id,)]

    chat.send('/model ollama:fixture-new\r')
    chat.expect('Switched model to ollama:fixture-new')
    config.write_text('providers: [not-valid\n')
    chat.send('/reload\r')
    chat.expect('Reload failed; session unchanged')
    assert len(chat.requests) == 2
    # Pasted control text also must not apply changes.
    config.write_text(original)
    chat.send(b'\x1b[200~/reload\x1b[201~\r')
    chat.expect('Type /reload directly')
    chat.send('draft after failed reload')
    chat.expect('draft after failed reload')
    assert len(chat.requests) == 2
    chat.send('\r')
    chat.expect('After failed reload')
    chat.expect_idle()
    request = chat.requests[2]
    assert request['model'] == 'fixture-new', request
    assert request['messages'][-1]['content'] == 'draft after failed reload', request
    assert chat.quit() == 0

print('OK: /reload refreshes configuration without sending or replacing the active session')
