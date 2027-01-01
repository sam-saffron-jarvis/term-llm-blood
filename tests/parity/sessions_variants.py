"""Extra data-bearing cases on disposable copies of pinned synthetic snapshots.

Run: python3 -B tests/parity/sessions_variants.py ABS_NATIVE CORPUS_DIR
"""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys

from session_schema_fixture import IsolatedCLI, isolated_root


def exercise(cli, corpus, version, setup, checks):
    source = cli.root / f'v{version}.db'
    target = source.with_suffix('.new')
    shutil.copyfile(corpus / f'sessions{version}', source)
    source.chmod(0o600)
    with closing(sqlite3.connect(source)) as db:
        assert db.execute('SELECT version FROM schema_version').fetchall() == [(version,)]
        db.executescript('PRAGMA foreign_keys=ON;' + setup)
    original = source.read_bytes()
    cli.run('db', 'migrate', 'sessions', source, target)
    assert original == source.read_bytes()
    cli.run('db', 'check', 'sessions', target)
    with closing(sqlite3.connect(target.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        assert db.execute('SELECT id,version FROM schema_version').fetchall() == [(1, 87)]
        for query, expected in checks:
            assert db.execute(query).fetchall() == expected, (version, query)
    print(f'PASS populated v{version}')


def main(binary, corpus):
    with isolated_root() as root:
        cli = IsolatedCLI(binary, Path(root))
        # Retired v38 side overlay: keep dormant fields on surviving roots,
        # clear references to removed rows, and honor the two dependent cascades.
        exercise(cli, corpus, 38, """
            ALTER TABLE sessions ADD COLUMN root_id TEXT REFERENCES sessions(id);
            ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'root' CHECK (kind IN ('root','side'));
            ALTER TABLE sessions ADD COLUMN side_state TEXT;
            UPDATE sessions SET root_id=id;
            CREATE INDEX idx_sessions_root_kind ON sessions(root_id,kind,updated_at DESC);
            CREATE UNIQUE INDEX idx_sessions_one_open_side ON sessions(root_id)
                WHERE kind='side' AND side_state='open';
            CREATE TABLE side_context_messages(side_session_id TEXT, sequence INTEGER);
            INSERT INTO sessions(id,provider,model,kind,root_id,side_state)
                VALUES('retired','p','m','side','s','open');
            INSERT INTO sessions(id,provider,model,root_id,parent_id)
                VALUES('child','p','m','retired','retired');
            INSERT INTO session_provider_state(session_id,provider_key,state)
                VALUES('retired','p',X'23'),('s','p',X'0012');
            INSERT INTO messages(session_id,role,parts,text_content,sequence)
                VALUES('retired','user','[]','retiredcanary',1);
        """, [
            ('SELECT id,kind,parent_id,root_id FROM sessions ORDER BY id',
             [('child', 'root', None, None), ('s', 'root', None, 's')]),
            ('SELECT session_id,state FROM session_provider_state', [('s', b'\x00\x12')]),
            ("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'retiredcanary'", []),
            ("SELECT name FROM sqlite_schema WHERE name='side_context_messages'", []),
        ])
        exercise(cli, corpus, 48, """
            INSERT INTO schema_version VALUES(48);
            UPDATE sessions SET message_count=98;
        """, [('SELECT message_count FROM sessions', [(2,)])])
        exercise(cli, corpus, 55, """
            INSERT INTO session_pending_interjections(session_id,id,message,created_at)
                VALUES('s','z','last',2),('s','b','next',1),('s','a','first',1);
            INSERT INTO session_steering_sequence VALUES('s',8);
            INSERT INTO projects(id,name,canonical_dir,created_at,updated_at,last_used_at)
                VALUES('a','Alpha','/synthetic/a',3,3,3),('b','Beta','/synthetic/b',4,4,4);
            UPDATE sessions SET project_id='b';
            DELETE FROM session_change_log;
        """, [
            ('SELECT message,acceptance_sequence,origin,owner_id FROM session_pending_steering '
             'ORDER BY acceptance_sequence', [(name, n, 'legacy_unknown', '')
                                              for n, name in enumerate(('first', 'next', 'last'), 1)]),
            ('SELECT sequence FROM session_steering_sequence', [(8,)]),
            ('SELECT id,sort_order FROM projects ORDER BY sort_order', [('b', 1), ('a', 2)]),
            ('SELECT kind FROM session_change_log', []),
        ])
        exercise(cli, corpus, 58, 'DROP TABLE session_model_usage;', [
            ('SELECT llm_ms,tool_ms FROM session_model_usage', []),
        ])
        exercise(cli, corpus, 65, """
            INSERT INTO session_agent_runs(child_session_id,parent_session_id,agent_name,prompt,
                run_status,stop_reason,notify_when_done,owner_instance_id,updated_at) VALUES
                ('a','s','test','synthetic','completed','',0,'test',1),
                ('b','s','test','synthetic','interrupted','host_restarted',0,'test',2),
                ('c','s','test','synthetic','failed','',1,'test',3),
                ('d','s','test','synthetic','running','',0,'test',4);
        """, [('SELECT child_session_id, notified_at IS NOT NULL FROM session_agent_runs ORDER BY child_session_id',
               [('a', 1), ('b', 0), ('c', 0), ('d', 0)])])
        exercise(cli, corpus, 67, """
            INSERT INTO completion_push_outbox(event_id,response_id,subscription_id,payload,status)
                VALUES('a','r1','sub',X'AA','pending'),('b','r2','sub',X'BB','delivered');
        """, [('SELECT event_id,status,last_error,hex(payload) FROM completion_push_outbox ORDER BY event_id',
               [('a', 'dead', 'legacy automatic notification retired', 'AA'), ('b', 'delivered', '', 'BB')])])
        exercise(cli, corpus, 76, """
            ALTER TABLE sessions DROP COLUMN turn_active_fence;
            UPDATE sessions SET active_ms=112, active_turns=2, has_active_time=1;
        """, [('SELECT active_ms,active_turns,has_active_time,turn_active_fence FROM sessions', [(112, 2, 1, 0)])])


if __name__ == '__main__':
    main(sys.argv[1], Path(sys.argv[2]))
