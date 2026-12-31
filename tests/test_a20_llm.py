import sys,threading,json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from scheduler_fixture import Scheduler,job
posts=[]
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        assert self.path=='/v1/chat/completions'
        posts.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
        data=b'data: {"choices":[{"index":0,"delta":{"content":"done: PEARS"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
with ThreadingHTTPServer(('127.0.0.1',0),Handler) as fake:
    threading.Thread(target=lambda:fake.serve_forever(.02),daemon=True).start()
    try:
        s=Scheduler(sys.argv[1]);s.config.write_text(s.config.read_text().replace(':1/v1',f':{fake.server_port}/v1'))
        with s:
            j=s.create(dict(job(),runner_type='llm',runner_config={'provider':'ollama','instructions':'say PEARS','cwd':str(s.root),'model':'tiny'}))
            r=s.wait(s.trigger(j['id'])['id']);assert r['status']=='succeeded' and 'done: PEARS' in r['response'],r
            assert len(posts)==1 and posts[0]['model']=='tiny' and not posts[0].get('tools')
    finally:fake.shutdown()
