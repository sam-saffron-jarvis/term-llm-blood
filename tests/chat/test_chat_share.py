"""Share uses an explicitly configured helper; no service is contacted."""
import json
import sqlite3
import sys
import termios

from chat_driver import Chat

HELPER = r'''
import json, os, stat, sys
from pathlib import Path
req = json.load(sys.stdin)
assert req['protocol'] == 'term-llm-share' and req['version'] == 1
assert req['request_id']
op = sys.argv[1]
if op == 'capabilities':
    print(json.dumps(dict(protocol=req['protocol'], version=1, provider=dict(id='fixture', name='Local fixture'),
                          operations=['create', 'update'], visibilities=['public', 'unlisted', 'private'],
                          default_visibility='unlisted')))
else:
    assert req['entrypoint'] == 'index.html'
    assert {f['name'] for f in req['files']} == {'session.md', 'index.html'}
    assert (Path.cwd().stat().st_mode & 0o777) == 0o700
    assert (Path('index.html').stat().st_mode & 0o777) == 0o600
    with (Path(os.environ['HOME']) / 'published.jsonl').open('a') as log:
        print(json.dumps(dict(op=op, req=req, html=Path('index.html').read_text(),
                              md=Path('session.md').read_text())), file=log)
    print(json.dumps(dict(protocol=req['protocol'], version=1, id='test-id',
                          url='http://127.0.0.1/test-only', visibility=req['visibility'])))
'''
CONFIG = 'share:\n  provider: command\n  timeout: 2s\n  command: ' + json.dumps([sys.executable, '-c', HELPER]) + '\n'

with Chat(['--session-db', 'share.db'], [['Transcript reply']], config_suffix=CONFIG, cols=105) as chat:
    log = chat.root / 'published.jsonl'
    db = chat.root / 'share.db'
    chat.send('saved transcript <i>\r')
    chat.expect('Transcript reply')
    chat.expect_idle()
    before = db.read_bytes()
    config = chat.root / '.config' / 'term-llm' / 'config.yaml'
    # Editing the live config cannot swap an executable into a running chat.
    config.write_text(config.read_text().replace(CONFIG, 'share:\n  provider: command\n  command: [/nonexistent/fixture]\n'))

    chat.send('/share raw\r')
    chat.expect('Raw reasoning sharing is disabled')
    chat.send('/share PUBLIC private\r')
    chat.expect('Usage: /share')
    chat.send(b'\x1b[200~/share public\x1b[201~\r')
    chat.expect('Type /share directly')
    assert not log.exists() and db.read_bytes() == before

    # Even Enter cannot confirm an unlisted share until its warnings are visible.
    termios.tcsetwinsize(chat.fd, (4, 105))
    chat.send('/share\r')
    chat.expect('Enlarge terminal to review')
    chat.send('\r')
    chat.read(.15)
    assert not log.exists()
    chat.send('\x1b')
    chat.read(.1)
    termios.tcsetwinsize(chat.fd, (24, 105))
    chat.read(.15)

    # Raw input already buffered before the preview cannot approve the share.
    chat.send('/share\r\r')
    chat.expect('Unlisted links are not private')
    chat.expect('Create share')
    chat.read(.15)
    assert not log.exists()
    chat.send(b'\x1b[200~\r\x1b[201~')
    chat.read(.1)
    assert not log.exists()
    chat.send('\x1b[B\r')
    chat.read(.15)
    assert not log.exists() and db.read_bytes() == before

    chat.send('/share private notools noimages\r')
    chat.expect('Visibility: private')
    chat.expect('Create share')
    chat.send('\r')
    chat.expect('Created new share')
    chat.expect('http://127.0.0.1/test-only')
    chat.send('q')
    chat.read(.1)

    chat.send('/share public\r')
    chat.expect('Update existing share')
    chat.send('\r')
    chat.expect('Updated existing share')
    chat.send('q')
    chat.read(.1)
    with sqlite3.connect(db) as conn:
        row, = conn.execute('SELECT share FROM blood_session_shares').fetchone()
    assert json.loads(row)['exclude_tools'] and json.loads(row)['exclude_images'], row

    chat.send('/share NEW unlisted\r')
    chat.expect('previous link may remain active')
    chat.expect('Create share')
    chat.send('\r')
    chat.expect('Created new share')
    chat.send('q')
    chat.read(.1)
    assert chat.quit() == 0
    assert len(chat.requests) == 1, chat.requests
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [entry['op'] for entry in entries] == ['create', 'update', 'create'], entries
    assert [entry['req'].get('id') for entry in entries] == [None, 'test-id', None], entries
    assert [entry['req']['visibility'] for entry in entries] == ['private', 'public', 'unlisted'], entries
    assert all('saved transcript &lt;i&gt;' in entry['html'] for entry in entries)
    assert all('Transcript reply' in entry['md'] and '/share' not in entry['md'] for entry in entries)

print('OK: share options, consent, update and new link use only the disposable helper')
