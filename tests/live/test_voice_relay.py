import sys,threading,json
from concurrent.futures import ThreadPoolExecutor
from voice_path_fixture import linked
from voice_fixture import SDP
with linked(sys.argv[1]) as (v,p),ThreadPoolExecutor(1) as worker:
    started=threading.Event();resume=threading.Event()
    def hold(data):
        started.set();assert resume.wait(5);return SDP
    v.answer=hold
    response=worker.submit(v.call,'POST','/v1/live/sessions',{'sdp':SDP})
    try:
        assert started.wait(3)
        assert v.call('GET','/v1/health')[0]==200
        assert p.api('GET','/healthz',token='')[0]==200
        assert not response.done()
    finally:resume.set()
    code,result=response.result(timeout=5);assert code==200 and result['sdp']==SDP
    assert v.call('DELETE','/v1/live/sessions/'+result['live_id'])[0]==200
    code,data=p.api('GET','/_proxy/api/requests');assert code==200
    row,=data['requests'];assert row['path']=='/live/sessions' and row['outcome']=='complete'
    text=json.dumps(data);assert all(x not in text for x in [v.key,v.token,'v=0','sdp','instructions'])
    print('Web and proxy both served health while a voice offer was outstanding. No SDP in request history.')
