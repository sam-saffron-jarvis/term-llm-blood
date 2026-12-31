"""Actual ask writes with private local upstream, opposite CLI reads, adds a second session, hands back."""
from web_chat_fixture import Chat
from contextlib import closing
import json,sqlite3,subprocess as sp,os,sys
from pathlib import Path

def exercise(binary,go):
    with Chat(binary) as c:
        h=c.w.home;env={**c.w.env,'XDG_DATA_HOME':str(h/'data')}
        def run(exe,*args):
            r=sp.run([exe,*args],env=env,cwd=h,stdin=sp.DEVNULL,capture_output=True,text=True,timeout=9)
            assert not r.returncode,(args,r.stderr[:130]);return r.stdout
        for first,other in [(go,binary),(binary,go)]:
            path=h/('go.db' if first==go else 'blood.db');flags=['--session-db',str(path)]
            if first!=go:run(binary,'db','init','sessions',path)
            for index,writer,reader in [(1,first,other),(2,other,first)]:
                c.answers=['answer '+str(index)];question='orchard '+str(index)
                assert 'answer '+str(index) in run(writer,*flags,'ask','--text','-p','ollama:tiny',question)
                run(go,*flags,'sessions','list')
                shown=run(reader,*flags,'sessions','show','--json','#'+str(index))
                assert question in shown and 'answer '+str(index) in shown,shown[:260]
                assert 'answer 1' in run(reader,*flags,'sessions','show','--json','#1')
            with closing(sqlite3.connect(path)) as db:
                assert db.execute('SELECT count(*) FROM sessions').fetchone()==(2,)
                assert db.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH 'orchard'").fetchone()==(2,)
                assert db.execute('pragma integrity_check').fetchone()==('ok',)
            print('PASS sessions handoff',Path(first).parent)
if os.getenv('GO_TERM_LLM'):exercise(sys.argv[1],os.environ['GO_TERM_LLM'])
