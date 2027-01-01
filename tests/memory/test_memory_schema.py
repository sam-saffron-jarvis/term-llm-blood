import sys,sqlite3,json
from contextlib import closing
from memory_fixture import Lab

def schema(go):
    with Lab(sys.argv[1]) as l:
        path='fragments/test/orchard.md'
        l.run('fragments','add',path,'--content','Pears are ripe in January.',go=go)
        with closing(sqlite3.connect(l.path)) as db:
            assert db.execute('pragma foreign_key_check').fetchall()==[]
            assert db.execute('pragma integrity_check').fetchall()==[('ok',)]
            assert dict(db.execute('select key,value from memory_meta'))['schema_version']=='12'
            obj=dict(db.execute('select name, sql from sqlite_schema where sql is not null'))
        result=json.loads(l.run('search','pears','--bm25-only','--json',go=not go))
        assert result[0]['path']==path,result
        return obj
with Lab(sys.argv[1]) as l:
    if l.go:
        go,blood=schema(True),schema(False)
        assert go==blood,[k for k in go.keys()|blood.keys() if go.get(k)!=blood.get(k)]
        print('v12: identical schema objects:',len(go),'cross-reader BM25 OK')
