"""Drive exec's live info viewer with controllable Chat Completions packets."""
import json
import time
from selector_driver import ITEMS,Session


def packet(content=None):
    delta = {} if content is None else {'content':content}
    choice = dict(index=0,delta=delta,finish_reason='stop' if content is None else None)
    return ('data: '+json.dumps(dict(object='chat.completion.chunk',choices=[choice]),ensure_ascii=False)+'\n\n').encode()


class Info(Session):
    def __init__(self, parts=('Hello ', 'world'), gap=.12, start=.12, framing='chunked',
                 status=200, raw=None, split=0, **kwargs):
        def serve(h, request):
            if raw is not None:
                packets = [p.encode() if isinstance(p,str) else p for p in raw]
            elif framing=='json':
                msg=dict(role='assistant',content=''.join(parts))
                packets=[json.dumps(dict(object='chat.completion',choices=[dict(index=0,message=msg,finish_reason='stop')])).encode()]
            else:
                packets=[packet(t) for t in parts]+[packet()+b'data: [DONE]\n\n']
            h.protocol_version='HTTP/1.1'
            h.close_connection=True
            try:
                h.send_response(status)
                h.send_header('Content-Type','application/json' if framing=='json' else 'text/event-stream')
                if framing=='chunked': h.send_header('Transfer-Encoding','chunked')
                elif framing!='close': h.send_header('Content-Length',str(sum(map(len,packets))))
                h.send_header('Connection','close');h.end_headers()
                for i,p in enumerate(packets):
                    time.sleep(gap if i else start)
                    step=split or max(1,len(p))
                    for j in range(0,len(p),step):
                        b=p[j:j+step]
                        if framing=='chunked': b=f'{len(b):x}\r\n'.encode()+b+b'\r\n'
                        h.wfile.write(b);h.wfile.flush()
                if framing=='chunked': h.wfile.write(b'0\r\n\r\n')
            except (BrokenPipeError,ConnectionResetError): pass
        kwargs['stdout_pipe']=True
        super().__init__(help_handler=serve,**kwargs)

    def open(self,index=0,key='i'):
        self.expect('something else...')
        self.send('j'*index)
        self.send(key)

    def leave(self,key='q'):
        self.send(key)
        self.expect('something else...')
