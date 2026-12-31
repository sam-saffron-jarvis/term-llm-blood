"""Hold back [DONE] until a real client has read the first SSE frame."""
import os,sys,json,http.client,subprocess as sp
from proxy_fixture import Proxy

def journey(binary,go):
    with Proxy(binary) as p:
        if go:
            sp.run([go,'serve','proxy','health','--port',str(p.port)],cwd=p.root,env=p.env,stdin=sp.DEVNULL,capture_output=True,check=True,timeout=6)
        caller=p.issue();token=caller['token'];discovery=p.discovery(token)
        models=p.api('GET','/local/models',token=token)
        assert models==(200,{'data':[{'id':'tiny'}]})
        c=http.client.HTTPConnection('127.0.0.1',p.port,timeout=2)
        p.gate.clear()
        try:
            c.request('POST','/local/chat/completions',json.dumps(dict(model='tiny',messages=[{'role':'user','content':'hello'}],stream=True)),{'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            r=c.getresponse();assert r.status==200 and 'text/event-stream' in r.getheader('Content-Type',''),r.status
            assert r.readline()==b'data: hello\n' and r.readline()==b'\n'
            assert p.api('GET','/healthz',token='')[0]==200
            p.gate.set();assert r.read()==b'data: [DONE]\n\n'
        finally:p.gate.set();c.close()
        assert [(m,path) for m,path,_,_ in p.seen]==[('GET','/v1/models'),('POST','/v1/chat/completions')]
        assert all(h.get('Authorization')=='Bearer '+p.key for _,_,h,_ in p.seen)
        assert p.api('DELETE','/_proxy/api/callers',{'id':caller['caller']['id']})[0]==200
        assert p.api('GET','/local/models',token=token)[0] in (401,403) and len(p.seen)==2
        print('PASS',binary,'discovery, models, SSE before release, health while streaming, revoke')
        return discovery,models

go=os.getenv('GO_TERM_LLM');blood=journey(sys.argv[1],go)
if go:assert journey(go,go)==blood
