"""Offline fixture-only matrix. Invoke after generating corpus.py snapshots."""
import json,sys,subprocess as sp,hashlib,tempfile,concurrent.futures,sqlite3,os
from contextlib import closing
from pathlib import Path
root=Path(sys.argv[1]).resolve();exe=Path(sys.argv[2]).resolve();scratch=Path(sys.argv[3]).resolve();scratch.mkdir(mode=0o700)
digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def run(*args):return sp.run([exe,'db',*args],env=dict(PATH='/usr/bin:/bin',HOME=str(scratch)),stdin=sp.DEVNULL,cwd=scratch,capture_output=True,timeout=45)
def facts(db):
    # SQL drift across ALTER/CREATE doesn't matter; signatures cover column, index and FK properties.
    result={};names=list(db.execute("select name,type from sqlite_schema where name not like 'sqlite_%'"))
    for name,typ in names:
        if typ=='table':
            result[name]=sorted(x[1:] for x in db.execute('pragma table_xinfo('+name+')'))
            result[name+'.fk']=sorted(x[2:] for x in db.execute('pragma foreign_key_list('+name+')'))
            result[name+'.indexes']=sorted((x[1],*x[2:]) for x in db.execute('pragma index_list('+name+')') if x[3]=='c')
        elif typ=='index':result[name]=[r[2:] for r in db.execute('pragma index_xinfo('+name+')')]
        else:result[name]=typ
    return result
expected={}
for kind in ('jobs','proxy','sessions'):
    target=scratch/kind;result=run('init',kind,target);assert not result.returncode,result.stderr
    with closing(sqlite3.connect(target)) as d:expected[kind]=facts(d)
def evaluate(item):
    kind,v=item;name=kind+str(v);source=root/name;out=scratch/name
    before=digest(source);p=run('migrate',kind,source,out);assert before==digest(source)
    if p.returncode:return (name,'failed',p.stderr.decode()[:145])
    if run('check',kind,out).returncode:return (name,'invalid',None)
    with closing(sqlite3.connect(out)) as db:
        if db.execute('pragma integrity_check').fetchall()!=[('ok',)] or db.execute('pragma foreign_key_check').fetchall():return (name,'integrity',None)
        if kind=='sessions':
            assert db.execute('select version from schema_version').fetchall()==[(87,)]
            assert db.execute("select text_content from messages where session_id='s' order by sequence").fetchall()==[('hello',),('world',)]
            assert db.execute("select count(*) from messages_fts where messages_fts match 'hello'").fetchone()==(1,)
        elif kind=='proxy':
            assert db.execute('pragma user_version').fetchone()==(17,)
            assert db.execute('select name from callers').fetchall()==[('example',)]
            assert db.execute('select count(*) from grants').fetchone()==(0,)
        else:
            assert db.execute('select version from jobs_v2_schema_version').fetchall()==[(2,)]
            assert db.execute("select name from jobs_v2").fetchall()==[('preserved',)]
        actual=facts(db);diff=[key for key in set(expected[kind])|set(actual) if expected[kind].get(key)!=actual.get(key)]
    if run('migrate',kind,source,out).returncode==0:raise RuntimeError('existing destination accepted')
    return name,'ok' if not diff else 'drift',sorted(diff)
items=[('sessions',i) for i in range(88)]+[('proxy',i) for i in range(1,18)]+[('jobs',i) for i in range(3)]
with concurrent.futures.ThreadPoolExecutor(4) as pool:rows=list(pool.map(evaluate,items))
(scratch/'report.json').write_text(json.dumps(rows,indent=2));from collections import Counter
print(Counter(x[1] for x in rows));print([x for x in rows if x[1]!='ok'][:2]);sys.exit(any(x[1]!='ok' for x in rows))
