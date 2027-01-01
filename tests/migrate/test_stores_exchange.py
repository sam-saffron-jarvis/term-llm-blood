"""Handoff: stop, snapshot, swap binaries, read and write, hand it back."""
import sys,os,sqlite3,shutil
from proxy_fixture import Proxy
from scheduler_fixture import Scheduler,job
from contextlib import closing
from pathlib import Path

def install(binary,path):
    # A just-stopped child may still hold its old executable inode briefly.
    tmp=Path(path).with_suffix('.next');shutil.copy2(binary,tmp);os.replace(tmp,path)

def snapshot(source,target):
    assert source.is_file(),source
    target.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
    target.touch(mode=0o600,exist_ok=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        assert dst.execute('pragma integrity_check').fetchall()==[('ok',)]
        assert not dst.execute('pragma foreign_key_check').fetchall()

def jobs(first,second):
    with Scheduler(first) as s:
        paths=[s.root/'data/term-llm-blood/jobs.sqlite3',s.root/'data/term-llm/jobs_v2.db']
        if first==go:paths.reverse()
        j=s.create(job('handoff',args=['BUCKET']));rid=s.trigger(j['id'])['id'];assert s.wait(rid)['stdout']=='BUCKET'
        s.stop();snapshot(*paths);install(second,s.exe);s.start()
        assert s.get('/v2/runs/'+rid)['stdout']=='BUCKET';assert s.get('/v2/runs/'+rid+'/events')['data']
        assert s.get('/v2/jobs/'+j['id'])['name']=='handoff';r2=s.trigger(j['id'])['id'];assert s.wait(r2)['stdout']=='BUCKET'
        s.stop();snapshot(*paths[::-1]);install(first,s.exe);s.start()
        assert s.get('/v2/runs/'+r2)['stdout']=='BUCKET';assert s.get('/v2/runs')['total']==2
        print('PASS jobs round trip',Path(first).parent)

def proxy(first,second):
    with Proxy(first) as p:
        paths=[p.root/'state/blood-proxy.sqlite3',p.root/'state/proxy.db']
        if first==go:paths.reverse()
        user=p.issue();token=user['token'];assert p.api('GET','/local/models',token=token)[0]==200
        p.stop();snapshot(*paths);install(second,p.bin);p.start()
        result=p.api('GET','/local/models',token=token);assert result[0]==200,result[0]
        other=p.issue(name='second');assert p.api('DELETE','/_proxy/api/callers',{'id':user['caller']['id']})[0]==200
        p.stop();snapshot(*paths[::-1]);install(first,p.bin);p.start()
        assert p.api('GET','/local/models',token=other['token'])[0]==200
        assert p.api('GET','/local/models',token=token)[0] in (401,403)
        print('PASS proxy round trip',Path(first).parent)

go=os.getenv('GO_TERM_LLM')
if go and __name__=='__main__':
    for check in (jobs,proxy):
        check(go,sys.argv[1]);check(sys.argv[1],go)
