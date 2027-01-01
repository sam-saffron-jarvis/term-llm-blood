"""Commit scope review and Git mutations stay in the disposable checkout."""
import subprocess
import termios

from chat_driver import Chat

with Chat(cwd='checkout', files={'checkout/old.txt': 'base\n'}, cols=100) as chat:
    repo = chat.root / 'checkout'
    env = dict(PATH='/usr/bin:/bin', HOME=str(chat.root), GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0')

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=repo, env=env, stderr=subprocess.STDOUT, timeout=6).decode().strip()

    git('init', '-q')
    git('config', 'user.name', 'Local Commit Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    git('add', '--', 'old.txt')
    git('commit', '-qm', 'Initial snapshot')
    initial = git('rev-parse', 'HEAD')
    (repo / 'old.txt').write_text('selected\n')
    (repo / 'private.txt').write_text('leave this file out\n')
    git('add', '--', 'old.txt')
    initial_index = (repo / '.git' / 'index').read_bytes()

    # The E already buffered before review must not approve staging.
    chat.send('/commit\re')
    chat.expect('Review commit scope')
    chat.expect('Staged only')
    chat.read(.12)
    assert (repo / '.git' / 'index').read_bytes() == initial_index
    # A bracketed paste likewise cannot select Everything or approve review.
    chat.send(b'\x1b[200~e\r\x1b[201~')
    chat.read(.15)
    chat.send('\x1b')
    chat.read(.12)
    assert git('rev-parse', 'HEAD') == initial
    assert (repo / '.git' / 'index').read_bytes() == initial_index
    assert git('diff', '--cached', '--name-only') == 'old.txt'

    termios.tcsetwinsize(chat.fd, (4, 100))
    chat.send('/commit\r')
    chat.expect('Enlarge terminal to review')
    chat.send('e')
    chat.read(.15)
    assert (repo / '.git' / 'index').read_bytes() == initial_index
    chat.send('\x1b')
    chat.read(.12)
    termios.tcsetwinsize(chat.fd, (24, 100))
    chat.read(.1)

    chat.send('/commit keep the private file local\r')
    chat.expect('Intent: keep the private file local')
    chat.send('f')
    chat.expect('[x] old.txt')
    chat.expect('[ ] private.txt')
    chat.send('\r')
    chat.expect('Commit message')
    assert git('rev-parse', 'HEAD') == initial
    assert git('diff', '--cached', '--name-only') == 'old.txt'

    # An external staged edit between review and Ctrl+S invalidates consent.
    (repo / 'old.txt').write_text('modified after review\n')
    git('add', '--', 'old.txt')
    chat.send('\x13')
    chat.expect('staged content changed')
    assert git('rev-parse', 'HEAD') == initial
    chat.send('\x1b')
    chat.read(.12)

    chat.send('/commit\r')
    chat.expect('Staged only')
    chat.send('s')
    chat.expect('Commit message')
    chat.send(b'\x15\x1b[200~Record reviewed change\n\nOnly the selected file.\x1b[201~')
    chat.expect('Only the selected file.')
    assert git('rev-parse', 'HEAD') == initial
    chat.send('\x13')
    chat.expect('Committed ')
    assert git('log', '-1', '--format=%B') == 'Record reviewed change\n\nOnly the selected file.'
    assert git('show', '--format=', '--name-only', 'HEAD') == 'old.txt'
    assert git('status', '--short') == '?? private.txt'
    assert not chat.requests
    assert chat.quit() == 0

print('OK: /commit cancellation, scope, stale review, and explicit commit')
