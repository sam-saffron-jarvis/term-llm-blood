import sys
from web_chat_fixture import Chat
with Chat(sys.argv[1]) as c:
    c.w.stop()
    p=c.w.home/'.config/term-llm/config.yaml'
    p.write_text(p.read_text()+'sessions:\n  enabled: false\n')
    c.w.start()
    assert c.send('in-memory only')[0]==200
    assert len(c.get('/v1/sessions')['sessions'])==1
    c.w.stop();c.w.start()
    assert c.get('/v1/sessions')['sessions']==[]
