"""Chat must retain a media preview until it has been dismissed."""
from chat_driver import Chat
from test_tools_profiles import call, finish

with Chat(args=('--tools','show_media'),turns=[call('show_media',{'path':'note.txt'}),['All done']]) as s:
    (s.root/'note.txt').write_text('Message 129: Jacaranda')
    s.send('Preview the note\r')
    s.expect('Message 129: Jacaranda')
    s.expect('[Enter or Esc to return to chat]')
    assert len(s.requests)==1
    s.send('\r')
    finish(s)
    assert 'Displayed a text preview' in s.requests[-1]['messages'][-1]['content']
print('OK: visible local preview dismissed before provider continuation')
