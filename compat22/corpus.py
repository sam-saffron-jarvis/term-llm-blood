"""Construct synthetic old DBs using Go's actual transitions (test-only overlay)."""
from pathlib import Path
import sys,tempfile,sqlite3,os,subprocess as sp,json
r=Path(sys.argv[1]).resolve();folder=Path(sys.argv[2]).resolve();folder.mkdir(mode=0o700)
os.umask(0o077)
if sp.check_output(['git','rev-parse','HEAD'],cwd=r,text=True).strip()!='721c9686607bf9bb97703061be88c7a424c90db4':sys.exit('unexpected Go revision')
source=(r/'internal/session/sqlite_migrations_test.go').read_text().split('func TestSessionOldestSupportedUnversionedFixtureMigratesWithData')[1].split('fixture := `')[1].split('`')[0]
proxy=(r/'internal/app/proxy/provider_migration_test.go').read_text().split('const proxySchemaV8 = `')[1].split('`')[0]
proxy=proxy.replace('authority TEXT','origin TEXT').replace(", created_by TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT ''",'')+'''PRAGMA user_version=1;
INSERT INTO callers(id,name,hash,created) VALUES('fixture','example','noncredential',100);
INSERT INTO grants(caller,route,origin) VALUES('fixture','old','https://example.invalid');'''
for name,script in [('sessions0',source),('proxy1',proxy)]:
    d=sqlite3.connect(folder/name);d.executescript(script);d.close()
with tempfile.TemporaryDirectory() as tmp:
    t=Path(tmp);overlay={}
    def add(dest,src):
        path=t/(str(len(overlay))+'.go');path.write_text(src);overlay[str(r/'internal'/dest/'zz_matrix22.go')]=str(path)
    add('session','''package session
import("database/sql";"fmt")
func Matrix22(db *sql.DB,dir string)error{
 if _,err:=db.Exec("CREATE TABLE schema_version(version INTEGER NOT NULL);INSERT INTO schema_version VALUES(0)");err!=nil{return err}
 for _,m:=range migrations{if err:=runSessionMigration(db,m);err!=nil{return err};if _,err:=db.Exec("VACUUM INTO ?",fmt.Sprintf("%s/sessions%d",dir,m.version));err!=nil{return err}}
 return nil}
''')
    add('app/proxy','''package proxy
import("database/sql";"fmt";"context";"github.com/term-llm/term-llm/internal/sqliteutil")
func Matrix22(db *sql.DB,dir string)error{
 for _,m:=range migrations{err:=sqliteutil.WithImmediateMigrationTx(context.Background(),db,func(tx sqliteutil.Executor)error{if e:=m.Up(tx);e!=nil{return e};_,err:=tx.Exec(fmt.Sprintf("PRAGMA user_version=%d",m.Version));return err});if err!=nil{return fmt.Errorf("proxy %d %w",m.Version,err)};if _,err:=db.Exec("VACUUM INTO ?",fmt.Sprintf("%s/proxy%d",dir,m.Version));err!=nil{return err}}
 return nil}
''')
    add('matrix22','''package main
import("os";"database/sql";"github.com/term-llm/term-llm/internal/session";"github.com/term-llm/term-llm/internal/app/proxy")
func main(){for _,name:=range []string{"sessions0","proxy1"}{db,err:=sql.Open("sqlite",os.Args[1]+"/"+name+".tmp");if err!=nil{panic(err)};db.SetMaxOpenConns(1);if name=="sessions0"{err=session.Matrix22(db,os.Args[1])}else{err=proxy.Matrix22(db,os.Args[1])};if err!=nil{panic(err)};db.Close()}}
''')
    import shutil
    for item in ['sessions0','proxy1']:shutil.copy2(folder/item,folder/(item+'.tmp'))
    manifest=t/'overlay.json';manifest.write_text(json.dumps({'Replace':overlay}));sp.run(['go','run','-trimpath','-buildvcs=false','-mod=readonly','-overlay',manifest,'./internal/matrix22',folder],cwd=r,env={**os.environ,'GOPROXY':'off','GOTOOLCHAIN':'local','GOWORK':'off'},check=True)
    for item in ['sessions0','proxy1']:(folder/(item+'.tmp')).unlink()
# Use Go's real jobs bootstrap, then back out the v2 covering index as
# InitSchema's v1 test does. The marker-free fixture is distinct from v1.
helper=Path(sys.argv[3]).resolve()
for v in range(3):
    p=folder/('jobs'+str(v));p.touch(mode=0o600);sp.run([helper,'jobs',p],check=True)
    db=sqlite3.connect(p)
    db.execute('''INSERT INTO jobs_v2(id,name,runner_type,runner_config,trigger_type,trigger_config) VALUES ('job_1','preserved','program','{"command":"/usr/bin/true"}','manual','{}')''')
    if v<2:
        db.execute('DROP INDEX idx_job_runs_v2_summary_by_id');db.execute('UPDATE jobs_v2_schema_version SET version=1')
    if v==0:db.execute('DROP TABLE jobs_v2_schema_version')
    db.commit();db.close()
