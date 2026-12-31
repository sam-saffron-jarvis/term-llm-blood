from chat_driver import Chat
with Chat() as s:
    for prefix, word, title in [('insp','inspect','Inspector'),('transc','transcript','Transcript')]:
        s.send('/'+prefix+'\t')
        s.expect('/'+word)
        assert title not in s.text[s._offset:]
        s.send('\r');s.expect(title)
        s.send('q');s.expect('Type a message')
    assert not s.requests
    assert s.quit()==0
