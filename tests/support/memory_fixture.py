from pathlib import Path
import tempfile,subprocess,os
class Lab:
    def __init__(self,binary):
        self.binary=str(Path(binary).resolve()); self.go=os.getenv('GO_TERM_LLM')
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name); self.path=self.root/'memory.db'
        self.env=dict(PATH='/usr/bin:/bin',HOME=str(self.root),TERM_LLM_SKIP_UPDATE_CHECK='1',TERM='dumb',LC_ALL='C.UTF-8')
    def __enter__(self):return self
    def __exit__(self,*a):self.tmp.cleanup()
    def run(self,*args,agent='alpha',go=False,ok=True,stdin=''):
        argv=[self.go if go else self.binary,'memory','--db',str(self.path)]
        if agent:argv+=['--agent',agent]
        p=subprocess.run(argv+list(map(str,args)),text=True,capture_output=True,cwd=self.root,env=self.env,input=stdin,timeout=15)
        assert (p.returncode==0)==ok,(argv[1:],p.returncode,p.stderr[:350],p.stdout[:180]);return p.stdout
