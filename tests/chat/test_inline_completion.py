#!/usr/bin/env python3
"""Inline composer choices insert text and never send a turn themselves."""
from chat_driver import Chat


ARGS = ('--no-session', '--approval', 'prompt', '--tools', 'none')
CONFIG = '''    models:
      - id: fixture
      - id: alternate
'''


def user_requests(chat):
    return [(request['model'], request['messages'][-1]['content']) for request in chat.requests]


# Pinned Go composer/emoji.go inserts on Tab or Enter and hides on Escape.
# A model mention inserts plain reference text; unlike /model it does not
# change the route. Both replace only the token under the caret.
with Chat(ARGS, [['Emoji OK'], ['Reference OK'], ['Dismissed OK']],
          cols=120, config_suffix=CONFIG) as chat:
    chat.send('Nice :thumbsup')
    chat.expect('👍  :thumbsup:')
    chat.send('\t')
    chat.expect('Nice 👍')
    assert not chat.requests
    chat.send('\r')
    chat.expect('Emoji OK')
    chat.expect_idle()

    chat.send('Compare @model:ollama:alternate')
    chat.expect('↑/↓ select · Enter/Tab insert')
    chat.send('\r')
    chat.expect('Compare ollama:alternate')
    assert len(chat.requests) == 1
    chat.send('\r')
    chat.expect('Reference OK')
    chat.expect_idle()

    chat.send('Literal :smile')
    chat.expect('😄  :smile:')
    chat.send('\x1b')
    chat.read(.14)
    assert len(chat.requests) == 2
    chat.send('\r')
    chat.expect('Dismissed OK')
    chat.expect_idle()
    assert user_requests(chat) == [('fixture', 'Nice 👍'), ('fixture', 'Compare ollama:alternate'),
                                   ('fixture', 'Literal :smile')], user_requests(chat)
    assert chat.quit() == 0


# Enter while the live popup owns it edits the separate draft, rather than
# steering with the unexpanded shortcode or interrupting the current reply.
with Chat(ARGS, [['stream-start'] + ['.'] * 15 + ['stream-end'], ['Next OK']],
          cols=120, gap=.09) as chat:
    chat.send('Main question\r')
    chat.expect('stream-start')
    chat.send('Next :smile')
    chat.expect('😄  :smile:')
    chat.send('\r')
    chat.expect('Next 😄')
    assert len(chat.requests) == 1
    chat.expect('stream-end')
    chat.expect_idle()
    chat.send('\r')
    chat.expect('Next OK')
    chat.expect_idle()
    assert user_requests(chat) == [('fixture', 'Main question'), ('fixture', 'Next 😄')]
    assert chat.quit() == 0

print('OK: emoji and model references insert only, keep the route, and preserve live drafts')
