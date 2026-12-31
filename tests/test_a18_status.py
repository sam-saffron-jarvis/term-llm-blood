import sys,json
from web_chat_fixture import Chat
with Chat(sys.argv[1]) as c:
    status,headers,_=c.send('test title')
    assert status==200
    sid=headers['x-session-id']
    row,=c.get('/v1/sessions/status?selected_session='+sid)['sessions']
    assert row['id']==sid and row['transcript_rev']==2 and not row['active_run']
    assert row['short_title']=='test title'
    headers={'Idempotency-Key':'test-request-1','Content-Type':'application/json'}
    for expected in (200,409):
        assert c.w.request('POST','/ui/v1/responses',b'{"input":"hi","stream":true}',headers)[0]==expected
    assert len(c.posts)==2
