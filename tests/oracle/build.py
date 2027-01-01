"""Build the optional offline schema upgrader without changing a Go source file."""
import sys,subprocess as sp,os,tempfile,json
from pathlib import Path
r=Path(sys.argv[1]).resolve();out=Path(sys.argv[2]).resolve();base=Path(__file__).resolve().parent
rev='721c9686607bf9bb97703061be88c7a424c90db4'
if sp.check_output(['git','rev-parse','HEAD'],cwd=r,text=True).strip()!=rev or sp.call(['git','diff','--quiet','HEAD','--','internal','go.mod','go.sum'],cwd=r):sys.exit('expected clean internal packages at '+rev)
with tempfile.TemporaryDirectory() as t:
    overlay=Path(t)/'overlay.json';mapping={str(r/'internal'/dest/'zz_copy22.go'):str(base/(name+'.go.txt')) for dest,name in [('app/proxy','proxy'),('session','sessions'),('dbcopy22','migrate')]};overlay.write_text(json.dumps({'Replace':mapping}))
    sp.run(['go','build','-buildvcs=false','-trimpath','-mod=readonly','-overlay',overlay,'-ldflags=-s -w','-o',out,'./internal/dbcopy22'],cwd=r,env={**os.environ,'GOPROXY':'off','GOTOOLCHAIN':'local','GOWORK':'off'},check=True)
