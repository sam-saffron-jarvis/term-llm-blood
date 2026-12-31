"""A durable pending pair precedes SSE, followed by an atomic completion pair."""
import http.client,json,sqlite3,sys,time
from contextlib import closing
from proxy_fixture import Proxy

for billing in ('unspecified','local'):
    p=Proxy(sys.argv[1]);p.cfg.write_text(p.cfg.read_text().replace('    enabled: true',f'    billing: {billing}\n    enabled: true'))
    with p:
        token=p.issue()['token'];p.gate.clear()
        with closing(sqlite3.connect((p.root/'state/blood-proxy.sqlite3').as_uri()+'?mode=ro',uri=True)) as db:
            def pair():
                row,=db.execute('select r.seq,r.outcome,r.data,m.data from requests r join money_history m on r.id=m.request_id').fetchall()
                seq,outcome,record,money=row
                meta=json.loads(record);entry=json.loads(money)
                assert meta['money']==entry['Money'] and entry['DeviceID']==meta['caller_id']
                assert meta['money']['billing']==billing
                return seq,outcome,meta['money']['kind']
            with closing(http.client.HTTPConnection('127.0.0.1',p.port,timeout=4)) as c:
                c.request('POST','/local/chat/completions','{"stream":true}',{'Authorization':'Bearer '+token,'Content-Type':'application/json'})
                r=c.getresponse();assert r.status==200 and r.readline()==b'data: hello\n'
                seq,outcome,kind=pair(); assert (outcome,kind)==('unknown','unmeasured')
                p.gate.set();assert r.read().endswith(b'data: [DONE]\n\n')
                assert pair()==(seq,'complete','none' if billing=='local' else 'unspecified')
print('OK: WAL snapshot sees one admission and its terminal money pair')
