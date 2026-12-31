import json,sys
from proxy_fixture import Proxy

for profile,payload,expected in [('ollama',{'done':True,'prompt_eval_count':72,'eval_count':18},(72,18)),('openai-compatible',{'usageMetadata':{'promptTokenCount':40,'candidatesTokenCount':12}},(40,12)),('openrouter',{'type':'message','usage':{'input_tokens':17,'output_tokens':1}},(17,1))]:
    for mode in ['auto','off']:
        p=Proxy(sys.argv[1]);p.cfg.write_text(p.cfg.read_text().replace('profile: openai',f'profile: {profile}\n    usage: {mode}'))
        class Endpoint(p.up.RequestHandlerClass):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps(payload).encode())
        p.up.RequestHandlerClass=Endpoint
        with p:
            token=p.issue()['token'];assert p.discovery(token)['providers'][0]['routes'][0]['profile']==profile
            assert p.api('POST','/local/chat/completions',{'model':'fixture'},token)==(200,payload)
            status,page=p.api('GET','/_proxy/api/requests');assert status==200
            record,=page['requests']
            if mode=='off':assert 'usage' not in record
            else:
                u=record['usage']['usage'];assert (u['input'],u['output'])==expected
print('OK: multiple static profiles, usage formats and explicit opt-out')
