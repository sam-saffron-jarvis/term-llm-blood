"""Anthropic fragmented tool events and custom exec through the real CLI."""
import json, subprocess, sys, threading, tempfile
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

cli=Path(sys.argv[1]).resolve()
requests=[]
class Fixture(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_POST(self):
        doc=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append((self.path,self.headers,doc))
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
        def send(**event):
            self.wfile.write(('data: '+json.dumps(event)+'\n\n').encode())
        if self.path=='/v1/messages':
            tool=len(requests)==1
            send(type='message_start',message={'id':'msg_a','role':'assistant','usage':{'input_tokens':5}})
            if tool:
                send(type='content_block_start',index=0,content_block={'type':'tool_use','id':'toolu_1','name':'read_file','input':{}})
                for part in ('{"path":','"ferry.txt"}'):
                    send(type='content_block_delta',index=0,delta={'type':'input_json_delta','partial_json':part})
            else:
                send(type='content_block_start',index=0,content_block={'type':'text','text':''})
                send(type='content_block_delta',index=0,delta={'type':'text_delta','text':'done'})
            send(type='content_block_stop',index=0)
            send(type='message_delta',delta={'stop_reason':'tool_use' if tool else 'end_turn'},usage={'output_tokens':3})
            send(type='message_stop')
        else:
            args={'suggestions':[{'command':'touch NOT_EXECUTED','explanation':'print only','likelihood':9}]}
            call={'index':0,'id':'c1','type':'function','function':{'name':'suggest_commands','arguments':json.dumps(args)}}
            send(choices=[{'index':0,'delta':{'tool_calls':[call]},'finish_reason':None}]);send(choices=[{'index':0,'delta':{},'finish_reason':'tool_calls'}])
            self.wfile.write(b'data: [DONE]\n\n')
with tempfile.TemporaryDirectory() as td, ThreadingHTTPServer(('127.0.0.1',0),Fixture) as srv:
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    home=Path(td);root=f'http://127.0.0.1:{srv.server_port}/v1'
    (home/'ferry.txt').write_text('circular-quay-729\n')
    (home/'test.yaml').write_text(f'providers:\n  anthropic:\n    api_key: fake-test-fixture\n    base_url: {root}\n  lab:\n    base_url: {root}\n    model: fixture\n')
    def run(*args):
        r=subprocess.run([cli,'--config','test.yaml',*args],env={'HOME':td,'PATH':'/usr/bin','LAB_API_KEY':'fixture-lab-key'},cwd=td,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=12)
        assert r.returncode==0,(r.stdout,r.stderr,len(requests));return r.stdout
    assert run('ask','--no-session','-p','anthropic:claude-sonnet-4-6','--porcelain','--no-spinner','--tools','read_file','read ferry.txt')=='done\n\n'
    assert len(requests)==2
    for path,h,d in requests:
        assert path=='/v1/messages' and h['x-api-key']=='fake-test-fixture' and h['anthropic-version']=='2023-06-01'
        assert d['model']=='claude-sonnet-4-6' and d['stream'] and d['max_tokens']>0
        assert sorted(t['name'] for t in d['tools'])==['manage_workspace','read_file']
        read_file, = (t for t in d['tools'] if t['name']=='read_file')
        assert 'input_schema' in read_file
    turns=d['messages']; use=turns[-2]['content'][-1];result=turns[-1]['content'][0]
    assert use['type']=='tool_use' and use['input']=={'path':'ferry.txt'} and use['id']=='toolu_1'
    assert result['type']=='tool_result' and result['tool_use_id']==use['id'] and 'circular-quay-729' in str(result['content'])
    assert run('exec','--print-only','-n','1','-p','lab','create a marker')=='touch NOT_EXECUTED\n'
    assert not (home/'NOT_EXECUTED').exists() and len(requests)==3
    path,h,d=requests[2];assert path=='/v1/chat/completions' and h['authorization']=='Bearer fixture-lab-key'
    assert d['model']=='fixture' and d['tools'][0]['function']['name']=='suggest_commands'
    srv.shutdown()
print('OK: Anthropic Messages tool round trip; inferred custom endpoint and exec print-only')
