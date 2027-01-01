"""A failed or wrong-kind migration cannot modify the input or publish a partial output."""
import sys,sqlite3
from contextlib import closing
from stores_fixture import Lab
for kind,sql in [('jobs','DROP INDEX idx_job_runs_v2_summary_by_id;UPDATE jobs_v2_schema_version SET version=1;'),('sessions','DROP TABLE session_spill_counters;UPDATE schema_version SET version=86;'),('proxy','PRAGMA user_version=18;')]:
    with Lab(sys.argv[1]) as l:
        l.init(kind);out=l.root/'result.db'
        with closing(sqlite3.connect(l.path)) as db:db.executescript(sql)
        original=l.path.read_bytes()
        assert l.cli('db','migrate','sessions' if kind!='sessions' else 'jobs',l.path,out).returncode and not out.exists()
        done=l.cli('db','migrate',kind,l.path,out)
        if kind=='proxy':assert done.returncode and not out.exists()
        else:
            assert not done.returncode and not l.cli('db','check',kind,out).returncode
            keep=out.read_bytes();assert l.cli('db','migrate',kind,l.path,out).returncode and out.read_bytes()==keep
        assert l.path.read_bytes()==original
with Lab(sys.argv[1]) as l:
    l.init('sessions')
    with closing(sqlite3.connect(l.path)) as db:db.executescript('ALTER TABLE sessions ADD COLUMN mismatched INTEGER;')
    assert l.check('sessions').returncode
