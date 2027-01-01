"""Loopback-only web -> Blood -> streamed provider. No Go helper on PATH."""
import json, threading, time, uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from web_fixture import Web

def payload(text,client=''):
    client=client or str(uuid.uuid4())
    return dict(stream=True,include_server_tools=True,no_project=True,agent='',client_message_id=client,
                input=[dict(type='message',role='user',client_message_id=client,content=text)])

class Chat:
    def __init__(self,binary):
        self.posts=[];self.answers=[];self.finished=threading.Event();self.delay=.01
        fixture=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                assert self.path=='/v1/chat/completions',self.path
                fixture.posts.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                answer=fixture.answers.pop(0) if fixture.answers else 'hello world'
                if isinstance(answer,int):
                    data=b'{"error":{"message":"UPSTREAM_PRIVATE_DETAIL"}}';self.send_response(answer);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
                mid=max(len(answer)//2,1);fixture.finished.clear()
                def event(text):
                    c=dict(index=0,delta={'content':text} if text is not None else {},finish_reason='stop' if text is None else None)
                    return ('data: '+json.dumps(dict(object='chat.completion.chunk',model='tiny',choices=[c]))+'\n\n').encode()
                first=event(answer[:mid]);rest=event(answer[mid:])+event(None)+b'data: [DONE]\n\n'
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(first)+len(rest)));self.end_headers();self.wfile.write(first);self.wfile.flush();time.sleep(fixture.delay);fixture.finished.set();self.wfile.write(rest)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.w=Web(binary,base_url='http://127.0.0.1:%s/v1'%self.server.server_port)
    def __enter__(self):
        threading.Thread(target=lambda:self.server.serve_forever(.025),daemon=True).start()
        try:self.w.__enter__();return self
        except BaseException:self.server.shutdown();self.server.server_close();raise
    def __exit__(self,*args):self.w.__exit__(*args);self.server.shutdown();self.server.server_close()
    def post(self,data,sid=''):
        headers={'Content-Type':'application/json'}
        if sid:headers['X-Term-LLM-Session-ID']=sid
        return self.w.request('POST','/ui/v1/responses',json.dumps(data).encode(),headers)
    def send(self,text,sid='',client='',previous=''):
        data=payload(text,client)
        if previous:data['previous_response_id']=previous
        return self.post(data,sid)
    def get(self,path):
        code,h,body=self.w.get('/ui'+path);assert code==200,(code,body[:140]);return json.loads(body)
