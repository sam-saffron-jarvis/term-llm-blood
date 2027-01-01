from pathlib import Path
import os,subprocess as sp,shutil,tempfile
class Lab:
    def __init__(self,binary):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.path=self.root/'copy.db'
        self.binary=Path(shutil.copy2(binary,self.root/'term-llm'));self.env=dict(PATH='/usr/bin:/bin',HOME=self.tmp.name,XDG_DATA_HOME=self.tmp.name+'/data',TERM_LLM_SKIP_UPDATE_CHECK='1')
    def __enter__(self):return self
    def __exit__(self,*args):self.tmp.cleanup()
    def cli(self,*args):return sp.run([self.binary,*args],env=self.env,cwd=self.root,stdin=sp.DEVNULL,text=True,capture_output=True,timeout=10)
    def init(self,kind):
        r=self.cli('db','init',kind,self.path);assert not r.returncode,(r.stdout,r.stderr);assert self.path.stat().st_mode & 0o077==0
    def check(self,kind):return self.cli('db','check',kind,self.path)
