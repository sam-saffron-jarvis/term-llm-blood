from pathlib import Path
import os,subprocess as sp,time,http.client,shutil,json,socket,tempfile

def job(name='example',command='/usr/bin/printf',args=None):
    return dict(name=name,runner_type='program',runner_config=dict(command=command,args=['HELLO'] if args is None else args),trigger_type='manual',trigger_config={})
class Scheduler:
    def __init__(self,binary,web=False,base=None):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.exe=self.root/'term-llm';shutil.copy2(binary,self.exe)
        self.web=web;self.base=base if base!=None else '/ui' if web else '';self.token='test-only-secret-1234';self.p=None
        self.env=dict(HOME=str(self.root),XDG_DATA_HOME=str(self.root/'data'),PATH='/usr/bin:/bin',TERM_LLM_SKIP_UPDATE_CHECK='1',TERM_LLM_JOBS_TOKEN=self.token)
        self.config=self.root/'.config/term-llm/config.yaml';self.config.parent.mkdir(parents=True);self.config.write_text('default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n    model: tiny\n    base_url: http://127.0.0.1:1/v1\n')
    def __enter__(self):
        try:self.start();return self
        except BaseException:self.__exit__();raise
    def __exit__(self,*args):self.stop();self.temp.cleanup()
    def start(self):
        with socket.socket() as s:s.bind(('127.0.0.1',0));self.port=s.getsockname()[1]
        self.url=f'http://127.0.0.1:{self.port}'+self.base;self.env['TERM_LLM_JOBS_SERVER']=self.url
        args=[self.exe,'serve']+(['web'] if self.web else [])+['jobs','--token',self.token,'--port',str(self.port)]
        if self.base:args+=['--base-path',self.base]
        self.p=sp.Popen(args,cwd=self.root,env=self.env,stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.PIPE)
        for i in range(100):
            if self.p.poll()!=None:raise AssertionError(self.p.stderr.read()[:500])
            try:
                with socket.create_connection(('127.0.0.1',self.port),timeout=.3):return self
            except OSError:time.sleep(.03)
        raise AssertionError('jobs server did not start')
    def stop(self):
        if self.p is not None:
            self.p.terminate()
            try:self.p.wait(timeout=4)
            except sp.TimeoutExpired:self.p.kill();self.p.wait()
            self.p.stderr.close();self.p=None
    def api(self,method,path,body=None):
        c=http.client.HTTPConnection('127.0.0.1',self.port,timeout=5)
        try:
            c.request(method,self.base+path,json.dumps(body) if body is not None else None,{'Content-Type':'application/json','Authorization':'Bearer '+self.token});r=c.getresponse();raw=r.read();return r.status,json.loads(raw)
        finally:c.close()
    def check(self,method,path,body=None):
        status,v=self.api(method,path,body);assert 200<=status<300,(status,path,v);return v
    def create(self,payload):return self.check('POST','/v2/jobs',payload)
    def trigger(self,jobid):return self.check('POST','/v2/jobs/'+jobid+'/trigger')
    def get(self,path):return self.check('GET',path)
    def wait(self,runid,timeout=6):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            r=self.get('/v2/runs/'+runid)
            if r['status'] not in ('queued','claimed','running','cancel_requested'):return r
            time.sleep(.05)
        raise AssertionError(r)
    def cli(self,*args):return sp.run([self.exe,'jobs',*args],env=self.env,cwd=self.root,timeout=6,stdin=sp.DEVNULL,text=True,capture_output=True)
