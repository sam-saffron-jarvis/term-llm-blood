"""Verify Go's model picker, reasoning cycle, deferred effort, and web mode in a real PTY."""
from chat_driver import Chat


CONFIG = '''    models:
      - id: fixture
        reasoning_efforts: [low, high]
        default_reasoning_effort: low
      - id: second-model
      - id: third-model
'''
ARGS = ['--no-session', '--tools', 'none', '--skills', 'none']

# /model and Ctrl+L open the same searchable modal. Dismissal never eats a
# draft; a chosen model or a bare model selector takes effect on the next turn.
with Chat(ARGS, [['picker reply'], ['direct reply']], cols=110, config_suffix=CONFIG) as chat:
    chat.send('/model\r')
    chat.expect('Select Model')
    chat.expect('Current model: ollama:fixture')
    chat.send('\x1b')
    chat.expect_idle()
    chat.send('draft survives\x0c')
    chat.expect('Select Model')
    # Pinned Go handleModelPickerDialogKey accepts Tab just like Enter.
    chat.send('second\t')
    chat.expect('Switched model to ollama:second-model')
    assert not chat.requests, chat.requests
    chat.send('\r')
    chat.expect('picker reply')
    chat.expect_idle()
    chat.send('/model third-model\r')
    chat.expect('Switched model to ollama:third-model')
    chat.send('third prompt\r')
    chat.expect('direct reply')
    chat.expect_idle()
    assert [(req['model'], req['messages'][-1]['content']) for req in chat.requests] == [
        ('second-model', 'draft survives'), ('third-model', 'third prompt'),
    ], chat.requests
    assert chat.quit() == 0

# A switch during a stream may not rewrite that request or drop a queued draft.
# Configured default low cycles to high (rather than cycling to low again).
slow = ['part'] * 15 + ['done-streaming']
with Chat(ARGS, [slow, ['second reply'], ['final reply']], cols=140, config_suffix=CONFIG) as chat:
    chat.send('/effort\r')
    chat.expect('Current effort: default. Available: low, high, default.')
    chat.send('first prompt\r')
    chat.expect('part')
    chat.send('\x12')
    chat.expect('Effort high queued; will apply at the next model turn.')
    chat.send('/effort\r')
    chat.expect('Queued: high (applies at next model turn).')
    chat.send('queued draft')
    chat.expect('done-streaming')
    chat.expect_idle()
    chat.send('\r')
    chat.expect('second reply')
    chat.expect_idle()
    chat.send('/effort default\r')
    chat.expect('Switched effort to default for ollama:fixture.')
    chat.send('last prompt\r')
    chat.expect('final reply')
    chat.expect_idle()
    assert [req['model'] for req in chat.requests] == ['fixture'] * 3
    assert [req['messages'][-1]['content'] for req in chat.requests] == ['first prompt', 'queued draft', 'last prompt']
    assert [req.get('reasoning_effort') for req in chat.requests] == ['low', 'high', 'low'], chat.requests
    assert chat.quit() == 0

# Unsupported mode requests are local; /search is an explicit opt-in and Ctrl+S
# toggles off without using the draft as a search query or sending it early.
with Chat(ARGS, [['web reply'], ['plain reply'], ['pasted-command reply']], cols=140) as chat:
    for command, notice in [('/pro status', 'Pro mode: off'),
                            ('/pro on', 'Pro mode is not supported by ollama:fixture'),
                            ('/fast', 'Fast mode is not supported for ollama:fixture'),
                            ('/ultrafast', 'Ultrafast mode is not supported for ollama:fixture'),
                            ('/search', 'Web search disabled.'),
                            ('/search', 'Web search enabled.')]:
        chat.send(command + '\r')
        chat.expect(notice)
    assert not chat.requests
    chat.send('web prompt\r')
    chat.expect('web reply')
    chat.expect_idle()
    chat.send('plain draft\x13')
    chat.expect('Web search disabled.')
    chat.send('\r')
    chat.expect('plain reply')
    chat.expect_idle()
    assert chat.requests[1]['messages'][-1]['content'] == 'plain draft'
    assert {tool['function']['name'] for tool in chat.requests[0]['tools']} >= {'web_search', 'read_url'}
    assert not chat.requests[1].get('tools')
    chat.send('\x1b[200~/search\x1b[201~\r')
    chat.expect('Type /search or press Ctrl+S to enable web search.')
    chat.send('no request from paste\r')
    chat.expect('pasted-command reply')
    chat.expect_idle()
    assert len(chat.requests) == 3 and not chat.requests[2].get('tools')
    assert chat.quit() == 0

# Launch policy beats a shortcut (Go toggles; Blood preserves explicit refusal).
with Chat(ARGS + ['--no-search'], [['no search reply']], cols=110) as chat:
    chat.send('\x13')
    chat.expect('Web search is disabled by this chat\'s tool policy.')
    chat.send('private question\r')
    chat.expect('no search reply')
    chat.expect_idle()
    assert not chat.requests[0].get('tools')
    assert chat.quit() == 0

print('OK: picker, shortcuts, live effort deferral, speed mode admission, and search envelopes')
