"""Native HTTP uses verified upstream TLS including DNS and IP identity checks."""
import json,ssl,subprocess,sys
from proxy_fixture import Proxy

for trust,host,san,ok in [(True,'localhost','DNS:localhost',True),(True,'127.0.0.1','IP:127.0.0.1',True),
                          (False,'127.0.0.1','IP:127.0.0.1',False),(True,'127.0.0.1','DNS:localhost',False)]:
    p=Proxy(sys.argv[1]);key=p.root/'tls.key';cert=p.root/'tls.crt'
    subprocess.run(['openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-noenc',
                    '-keyout',key,'-out',cert,'-days','1','-subj','/CN=fixture','-addext','subjectAltName='+san],
                    cwd=p.root,stdin=subprocess.DEVNULL,env=p.env,check=True,capture_output=True)
    if trust:p.env['SSL_CERT_FILE']=str(cert)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    names=[];context.set_servername_callback(lambda sock,name,ctx:names.append(name))
    msg={"model":"tls-fixture"}
    size=len(json.dumps({"echo":msg}).encode())
    class Sized(p.up.RequestHandlerClass):
        def end_headers(self):
            self.send_header("Content-Length", str(size))
            super().end_headers()
    p.up.RequestHandlerClass=Sized
    original=p.up.get_request
    def accept():
        s,addr=original()
        return context.wrap_socket(s,server_side=True),addr
    p.up.get_request=accept
    p.cfg.write_text(p.cfg.read_text().replace('http://127.0.0.1:',f'https://{host}:').replace('allow_insecure_http: true','allow_insecure_http: false'))
    with p:
        token=p.issue()['token']
        status,reply=p.api('POST','/local/chat/completions',msg,token)
        if ok:
            assert (status,reply)==(200,{'echo':msg}),status
            assert len(p.seen)==1 and p.seen[0][1]=='/v1/chat/completions'
            assert names==(['localhost'] if host=='localhost' else [None]),names
        else:
            assert status==502 and not p.seen,status
        row,=p.api('GET','/_proxy/api/requests')[1]['requests']
        assert row['status']==status and row['outcome']==('complete' if ok else 'error')
print('OK: HTTPS DNS, IP, SNI, trust and hostname verification; no remote traffic')
