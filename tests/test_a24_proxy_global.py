"""Hold all eight slots at once and check the limit across three callers."""
import http.client,sys,contextlib,threading
from proxy_fixture import Proxy
with Proxy(sys.argv[1],flags=["--max-concurrent","8"]) as p,contextlib.ExitStack() as cleanup:
    tokens=[p.issue('account'+str(i))['token'] for i in range(3)]
    class Held(p.up.RequestHandlerClass):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']));self.send_response(200)
            self.send_header('Content-Type','text/event-stream');self.end_headers()
            self.wfile.write(b'data: first\n\n');self.wfile.flush()
            if p.gate.wait(15):self.wfile.write(b'data: [DONE]\n\n')
    p.up.RequestHandlerClass=Held;p.gate.clear();responses=[]
    for i in range(8):
        c=cleanup.enter_context(contextlib.closing(http.client.HTTPConnection('127.0.0.1',p.port,timeout=4)))
        c.request('POST','/local/chat/completions','{"stream":true}',{'Content-Type':'application/json','Authorization':'Bearer '+tokens[i%2]})
        r=cleanup.enter_context(c.getresponse());assert r.status==200 and r.readline()==b'data: first\n' and r.readline()==b'\n';responses.append(r)
    assert p.api('GET','/local/models',token=tokens[2])[0]==503
    assert p.api('GET','/healthz',token='')[0]==200
    p.gate.set();assert all(r.read()==b'data: [DONE]\n\n' for r in responses)
    assert p.api('GET','/local/models',token=tokens[2])[0]==200
    print('8 simultaneous open streams; ninth 503; ninth after release 200')
