"""Native ask/chat approval denials must not change the requested file."""
import json

from ask_driver import Ask, tool
from chat_driver import Chat

PATH = 'note.txt'
ARGS = {'path': PATH, 'old_text': 'before', 'new_text': 'after'}
DENIED = 'Error [PERMISSION_DENIED]: access denied: note.txt'


def check_denial(session):
    session.expect('Allow edit_file?')
    session.expect('Edit preview: - "before"  + "after"')
    session.expect('y/n')
    assert (session.root / PATH).read_text() == 'before\n'
    session.send('n')
    session.expect('Approval finished')
    assert (session.root / PATH).read_text() == 'before\n'
    assert session.requests[-1]['messages'][-1]['content'] == DENIED


with Ask(args=('--approval', 'prompt', '--tools', 'edit_file'), tty=True,
         files={PATH: 'before\n'},
         turns=[[tool(name='edit_file', arguments=json.dumps(ARGS))], ['Approval finished']]) as ask:
    check_denial(ask)
    assert ask.finish() == 0

with Chat(args=('--approval', 'prompt', '--tools', 'edit_file'),
          turns=[{'calls': [('c1', 'edit_file', ARGS)]}, ['Approval finished']]) as chat:
    (chat.root / PATH).write_text('before\n')
    chat.send('Edit the note\r')
    check_denial(chat)
    chat.expect_idle(timeout=6)
    assert chat.quit() == 0

with Ask(args=('--approval', 'prompt', '--tools', 'edit_file'), tty=True,
         files={PATH: 'before\n'},
         turns=[[tool(name='edit_file', arguments=json.dumps(ARGS))], ['Approval finished']]) as resized:
    resized.expect('y/n')
    resized.resize(64, 20)
    resized.expect('Allow edit_file?')
    resized.expect('y/n')
    resized.send('n')
    assert resized.finish() == 0
    assert resized.requests[-1]['messages'][-1]['content'] == DENIED
    assert (resized.root / PATH).read_text() == 'before\n'

with Ask(args=('--approval', 'prompt', '--tools', 'edit_file'), tty=True, cols=16, rows=4,
         files={PATH: 'before\n'},
         turns=[[tool(name='edit_file', arguments=json.dumps(ARGS))], ['Approval finished']]) as narrow:
    assert narrow.finish() == 0
    assert (narrow.root / PATH).read_text() == 'before\n'
    assert 'arguments do not fit' in narrow.requests[-1]['messages'][-1]['content']

print('OK: shared edit preview and exact denial; narrow approval fails closed')
