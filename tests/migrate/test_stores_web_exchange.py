"""Session list and actual transcript retrieval across the two Web servers."""
import sys,os
from web_chat_fixture import Chat,payload
from test_stores_exchange import snapshot,install

def check(first,other,go):
    with Chat(first) as c:
        data=payload('start with pears');data.pop('no_project')
        status,h,body=c.post(data);assert status==200 and b'hello' in body
        sid=h['x-session-id'];c.w.stop()
        paths=[c.w.home/'.local/share/term-llm/sessions.db',c.w.home/'.local/share/term-llm-blood/web.sqlite3']
        if first!=go:paths.reverse()
        snapshot(*paths);install(other,c.w.exe);c.w.start()
        status,_,body=c.w.get('/ui/v1/sessions');assert status==200 and sid.encode() in body,(status,body[:160])
        status,_,body=c.w.get('/ui/v1/sessions?include_transcript=true&selected_session='+sid);assert status==200 and b'pears' in body and b'hello world' in body,(status,body[:160])
        if other!=go:
            status,_,body=c.send('one more turn',sid);assert status==200 and b'response.completed' in body,(status,body[:160]);assert 'start with pears' in str(c.posts[-1]);c.w.stop();snapshot(*paths[::-1]);install(go,c.w.exe);c.w.start()
            status,_,body=c.w.get('/ui/v1/sessions/'+sid+'/messages');assert status==200 and b'one more turn' in body
        print('PASS web history',first,other)
go=os.getenv('GO_TERM_LLM')
if go:check(go,sys.argv[1],go);check(sys.argv[1],go,go)
