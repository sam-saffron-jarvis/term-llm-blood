"""The configured chat budget counts provider attempts and can exceed eight."""
from chat_driver import Chat


calls = [{'calls': [(f'read-{i}', 'read_file', {'path': 'fixture.txt'})]}
         for i in range(9)]
with Chat(['--no-session', '--tools', 'read_file', '--max-turns=10'],
          calls + [['reached turn ten']], gap=.01, start=.01) as chat:
    (chat.root / 'fixture.txt').write_text('fixture contents\n')
    chat.send('read the fixture\r')
    chat.expect('reached turn ten', 12)
    assert len(chat.requests) == 10, len(chat.requests)
    assert chat.requests[-2]['messages'][-1]['role'] == 'tool', chat.requests[-2]
    assert chat.requests[-1]['messages'][-2]['tool_call_id'] == 'read-8', chat.requests[-1]
    assert chat.requests[-1]['messages'][-1] == {
        'role': 'user',
        'content': '<developer>\nIMPORTANT: Do not call any tools. Use the information already retrieved and answer directly.\n</developer>',
    }, chat.requests[-1]
    assert chat.quit() == 0

print('OK: chat respects an explicit provider-turn budget above eight')
