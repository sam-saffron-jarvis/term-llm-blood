"""Exercise the overlapping signaling path only. No provider inference or host delegation."""
import base64,hashlib,os,sys,json
from voice_fixture import Voice,SDP

def check(binary):
    v=Voice(binary)
    side=[]
    class Synthetic(v.up.RequestHandlerClass):
        protocol_version='HTTP/1.1'
        def do_POST(self):
            self.protocol_version='HTTP/1.0';self.close_connection=True;super().do_POST()
        def do_GET(self):
            if self.path!='/v1/live/sessions/sess_fixture/attach':return self.send_error(404)
            side.append(self.path)
            # RFC 6455 opening handshake for Go's additional control socket.
            value=self.headers['Sec-WebSocket-Key']+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
            self.send_response(101);self.send_header('Connection','Upgrade');self.send_header('Upgrade','websocket')
            self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1(value.encode()).digest()).decode());self.end_headers()
            self.connection.settimeout(6);self.close_connection=True
            try:
                if self.connection.recv(4096):
                    msg=b'{"type":"session.closed"}'
                    self.connection.sendall(bytes([129,len(msg)])+msg+bytes([136,2,3,232]))
            except OSError:pass
    v.up.RequestHandlerClass=Synthetic
    with v:
        path='/v1/live/sessions';status,data=v.call('POST',path,{'sdp':SDP});assert status==200,(status,str(data)[:190],len(v.seen))
        assert data['transport']=='webrtc' and data['sdp']==SDP and data['session_id'] and data['live_id']
        code,ended=v.call('DELETE',path+'/'+data['live_id']);assert code==200 and ended['status']=='ended'
        (path,_,body),=v.seen;req=json.loads(body);session=req['session']
        print('start/end',status,code,'transport',data['transport'],'sideband',len(side),'delegation',session.get('delegation',{}).get('type','none'))
        return (path,req['transport'],session['model'],session['audio']['output']['voice']),len(side)
if os.getenv('GO_TERM_LLM'):
    b,nb=check(sys.argv[1]);g,ng=check(os.environ['GO_TERM_LLM']);assert b==g and nb==0 and ng==1
