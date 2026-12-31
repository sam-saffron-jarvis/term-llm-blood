"""Real binaries and distinct temporary roots, same operator, caller, and workload."""
import os,sys,http.client,json,time
from proxy_fixture import Proxy

def run(exe):
    with Proxy(exe) as p:
        c=p.issue();headers={'Authorization':'Bearer '+c['token'],'Content-Type':'application/json'}
        stream=http.client.HTTPConnection('127.0.0.1',p.port,timeout=3)
        try:
            p.gate.clear();stream.request('POST','/local/chat/completions',json.dumps(dict(model='tiny',messages=[],stream=True)),headers)
            r=stream.getresponse();assert r.status==200 and r.readline()==b'data: hello\n' and r.readline()==b'\n'
            assert p.api('GET','/local/models',token=c['token'])==(200,{'data':[{'id':'tiny'}]})
            assert not p.gate.is_set()
            p.gate.set();assert r.read()==b'data: [DONE]\n\n'
        finally:p.gate.set();stream.close()
        end=time.monotonic()+2
        while True:
            code,doc=p.api('GET','/_proxy/api/requests?caller='+c['caller']['id']);assert code==200
            rows=doc['requests']
            if len(rows)==2 and all(x.get('status')==200 and x.get('ended') for x in rows):break
            assert time.monotonic()<end,[(r.get('status'),r.get('outcome')) for r in rows];time.sleep(.02)
        assert all(c['caller']['id']==r['caller_id'] for r in rows)
        sample=sorted((r['method'],r['route'],r['path'],r['status'],r['outcome']) for r in rows)
        print('GET during held SSE and admin history:',sample)
        return sample
blood=run(sys.argv[1]);go=os.getenv('GO_TERM_LLM')
if go:assert run(go)==blood
