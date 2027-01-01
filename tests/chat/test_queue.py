"""Enter during a reply queues the line; cancelling sends nothing more."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat


def prompts(chat):
    return [request['messages'][-1]['content'] for request in chat.requests]


slow = ['part'] * 30
# Go engine/turn_completion.go continues the same run at a text boundary.
with Chat(['--no-session'], [slow, ['steered reply']]) as chat:
    chat.send('first\r')
    chat.expect('part')
    chat.send('second\r')
    chat.expect('second (will incorporate)')
    chat.send('third\r')
    chat.expect('steered reply')
    chat.expect_idle()
    assert chat.quit() == 0
    assert prompts(chat) == ['first', 'third'], prompts(chat)
    messages = chat.requests[1]['messages']
    assert messages[-3] == {'role': 'assistant', 'content': 'part' * len(slow)}, messages
    assert [m['content'] for m in messages[-2:]] == ['second', 'third'], messages

# Pinned Go chat_keys.go gives Esc priority to rushing accepted guidance,
# preserving the separate draft; Ctrl+C (not Esc) stops without replacing.
with Chat(['--no-session', '--tools', 'ask_user'], [slow, ['rushed reply'], ['draft reply']]) as chat:
    chat.send('first\r')
    chat.expect('part')
    chat.send('second\rthird\rdraft')
    chat.expect('third (will incorporate)')
    chat.send('\x1b')
    chat.expect('rushed reply')
    chat.expect_idle()
    assert prompts(chat) == ['first', 'third'], prompts(chat)
    rushed = chat.requests[1]['messages']
    assert 'previous run was interrupted to deliver pending steering' in rushed[-2]['content']
    assert rushed[-2]['content'].endswith('\n\nsecond'), rushed
    chat.send('\r')
    chat.expect('draft reply')
    assert prompts(chat) == ['first', 'third', 'draft'], prompts(chat)
    chat.expect_idle()
    assert chat.quit() == 0

# Pinned Go handlers_test.go: selection starts at the last queued message,
# Up goes to its predecessor, and Delete removes only that selected input.
with Chat(['--no-session'], [slow, ['remaining reply']]) as chat:
    chat.send('first\r')
    chat.expect('part')
    chat.send('remove this\rkeep this\r')
    chat.expect('keep this (will incorporate)')
    chat.send('\x1b[A\x1b[A')
    chat.expect('remove this (will incorporate)  [selected]')
    chat.send('\x1b[3~')
    chat.expect('Queued message removed.')
    chat.expect('remaining reply')
    chat.expect_idle()
    assert prompts(chat) == ['first', 'keep this'], prompts(chat)
    assert chat.quit() == 0

print('OK: lines entered during a reply run in order, and cancelling keeps them unsent')
