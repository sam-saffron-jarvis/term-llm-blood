"""Exercise a single installed executable without credentials, SDK or remote access."""
import http.client,os,socket,subprocess as sp,shutil,tempfile,time
from pathlib import Path

def setup(binary,home,base_url='http://127.0.0.1:1/v1'):
    dest=home/'term-llm';shutil.copy2(binary,dest)
    config=home/'.config/term-llm/config.yaml';config.parent.mkdir(parents=True)
    config.write_text('default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n    model: tiny\n    base_url: '+base_url+'\n    api_key: demo\n')
    env=dict(HOME=str(home),PATH='/usr/bin:/bin',TERM_LLM_CONFIG=str(config),XDG_CONFIG_HOME=str(home/'.config'),TERM_LLM_SKIP_UPDATE_CHECK='1')
    return dest,env

def cli(binary,*args):
    with tempfile.TemporaryDirectory() as h:
        exe,env=setup(binary,Path(h));return sp.run([exe,*args],env=env,cwd=h,text=True,capture_output=True,timeout=4,stdin=sp.DEVNULL)

class Web:
    def __init__(self,binary,*args,auth=False,platform=False,base_url='http://127.0.0.1:1/v1'):
        self.temp=tempfile.TemporaryDirectory(); self.home=Path(self.temp.name);self.exe,self.env=setup(binary,self.home,base_url)
        self.args=['serve']+(['--platform'] if platform else [])+['web']+([] if auth else ['--no-auth'])+list(args)
    def start(self):
        with socket.socket() as s:s.bind(('127.0.0.1',0));self.port=s.getsockname()[1]
        self.process=sp.Popen([self.exe,*self.args,'--port',str(self.port)],cwd=self.home,env=self.env,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.STDOUT)
        for _ in range(150):
            if self.process.poll() is not None:raise AssertionError(self.process.stdout.read()[:400])
            try:
                with socket.create_connection(('127.0.0.1',self.port),timeout=.2):return self
            except OSError:time.sleep(.02)
        raise AssertionError('did not start')
    def stop(self):
        if not hasattr(self,'process'):return
        self.process.terminate()
        try:self.process.wait(timeout=2)
        except sp.TimeoutExpired:self.process.kill();self.process.wait()
        self.process.stdout.close()
    def __enter__(self):
        try:return self.start()
        except BaseException:self.__exit__();raise
    def __exit__(self,*args):self.stop();self.temp.cleanup()
    def request(self,method,path,body=b'',headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=6)
        try:
            conn.request(method,path,body,headers or {});r=conn.getresponse();return r.status,{k.lower():v for k,v in r.getheaders()},r.read()
        finally:conn.close()
    def get(self,path,headers=None):return self.request('GET',path,headers=headers)
