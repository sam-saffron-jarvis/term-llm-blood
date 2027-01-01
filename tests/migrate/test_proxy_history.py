"""Portable populated proxy history migration; optional pinned Go test oracle.

Only the candidate CLI is in its private bin directory. No server is started.
The optional --go-helper must be the pinned tests/oracle helper, used *only* on a
separate private synthetic copy. Neither that helper nor the corpus is needed
for the ordinary test.
"""

import argparse
import hashlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

from session_schema_fixture import IsolatedCLI, isolated_root, snapshot


# Pinned Go 721c9686 historical catalog (also present in tests/oracle proxy
# vintages 1, 11 and 16). Each starter gets its own schema, not a relabelled
# current database. All row values below are independent synthetic inputs.
BASE = """
CREATE TABLE configuration (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE requests (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, started INTEGER NOT NULL, caller TEXT NOT NULL, route TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, outcome TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX requests_time ON requests(started,seq);
CREATE INDEX requests_caller ON requests(caller,seq);
CREATE INDEX requests_route ON requests(route,seq);
"""
V1 = """
CREATE TABLE secrets (name TEXT PRIMARY KEY, origin TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE callers (id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL, created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE grants (caller TEXT NOT NULL, route TEXT NOT NULL, origin TEXT NOT NULL, PRIMARY KEY(caller,route));
"""
V11_COMMON = """
CREATE TABLE callers (id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL, created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX callers_external_id ON callers(external_id) WHERE external_id != '' AND revoked = 0;
CREATE TABLE accounts (name TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, generation INTEGER NOT NULL, expires INTEGER NOT NULL, updated INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE money_settings(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);
INSERT INTO money_settings VALUES(1,'{}');
CREATE TABLE money_history(request_id TEXT PRIMARY KEY,started INTEGER NOT NULL,caller TEXT NOT NULL,route TEXT NOT NULL,data TEXT NOT NULL);
CREATE INDEX money_history_started ON money_history(started,request_id);
CREATE TABLE admin_keys (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL,
 created INTEGER NOT NULL, last_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE claude_shared_enrollment (
 account TEXT PRIMARY KEY, caller TEXT NOT NULL, route TEXT NOT NULL,
 authority TEXT NOT NULL, expires INTEGER NOT NULL, reserved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE secrets (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX requests_method ON requests(method);
CREATE INDEX requests_outcome ON requests(outcome);
CREATE INDEX requests_paths ON requests(
 (CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END),
 (COALESCE(CASE WHEN json_valid(data) THEN json_extract(data,'$.local_prefix') END,'')||ltrim(path,'/'))
);
"""
V11_GRANTS = """
CREATE TABLE grants (caller TEXT NOT NULL, route TEXT NOT NULL, authority TEXT NOT NULL, PRIMARY KEY(caller,route));
"""
V16_TAIL = """
CREATE TABLE grants (caller TEXT NOT NULL, route TEXT NOT NULL, authority TEXT NOT NULL, client_values TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(caller,route));
CREATE TABLE money_rollup (
 slot INTEGER NOT NULL, client TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, currency TEXT NOT NULL,
 first_ms INTEGER NOT NULL, first_id TEXT NOT NULL, label TEXT NOT NULL,
 cost INTEGER NOT NULL, cost_count INTEGER NOT NULL, estimated INTEGER NOT NULL,
 plan_cost INTEGER NOT NULL, plan_count INTEGER NOT NULL, plan_known INTEGER NOT NULL,
 tokens INTEGER NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL, cache_read INTEGER NOT NULL, cache_write INTEGER NOT NULL,
 token_known INTEGER NOT NULL, unknown_cost INTEGER NOT NULL, unknown_tokens INTEGER NOT NULL, plan INTEGER NOT NULL,
 projection INTEGER NOT NULL,
 PRIMARY KEY(projection, slot, client, provider, model, currency)
) WITHOUT ROWID;
CREATE TABLE money_rollup_dirty(slot INTEGER PRIMARY KEY, revision BLOB NOT NULL) WITHOUT ROWID;
CREATE TRIGGER money_rollup_insert AFTER INSERT ON money_history BEGIN
 INSERT INTO money_rollup_dirty VALUES (NEW.started/900000,randomblob(16))
 ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;
END;
CREATE TRIGGER money_rollup_update AFTER UPDATE ON money_history BEGIN
 INSERT INTO money_rollup_dirty VALUES (OLD.started/900000,randomblob(16))
 ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;
 INSERT INTO money_rollup_dirty SELECT NEW.started/900000,randomblob(16) WHERE OLD.started/900000 != NEW.started/900000
 ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;
END;
CREATE TRIGGER money_rollup_delete AFTER DELETE ON money_history BEGIN
 INSERT INTO money_rollup_dirty VALUES (OLD.started/900000,randomblob(16))
 ON CONFLICT(slot) DO UPDATE SET revision=excluded.revision;
END;
CREATE TABLE structured_secrets (name TEXT PRIMARY KEY, format TEXT NOT NULL CHECK(format IN ('json','pem')), ciphertext BLOB NOT NULL CHECK(length(ciphertext) > 0));
CREATE TABLE mcp_servers (
 id TEXT PRIMARY KEY, registration TEXT UNIQUE NOT NULL, version INTEGER NOT NULL,
 data TEXT NOT NULL, secret BLOB, token BLOB
);
CREATE TABLE mcp_approvals (
 registration TEXT NOT NULL REFERENCES mcp_servers(registration),
 caller TEXT NOT NULL REFERENCES callers(id), epoch TEXT NOT NULL,
 authority TEXT NOT NULL, approval TEXT UNIQUE NOT NULL, PRIMARY KEY(registration,caller)
);
CREATE TRIGGER mcp_revoke AFTER UPDATE OF revoked ON callers WHEN NEW.revoked != 0 BEGIN
 UPDATE mcp_servers SET version=version+1 WHERE registration IN
 (SELECT registration FROM mcp_approvals WHERE caller=NEW.id);
 DELETE FROM mcp_approvals WHERE caller=NEW.id;
END;
CREATE TABLE spend_renames (
 previous TEXT NOT NULL, through_revision INTEGER NOT NULL, provider TEXT NOT NULL,
 PRIMARY KEY(previous, through_revision)
);
"""

SLOT = 900_000
DAY_SLOTS = 96
DATED = 1_704_164_645_017  # 2024-01-02 UTC with nonzero milliseconds
START = datetime(1970, 1, 1, tzinfo=timezone.utc)
CALLER = 'orchard-caller'
NAME = 'Fictional orchard café 雪'
ROUTE = 'orange'
PROVIDER = 'orchard-payg'
CREATED = DATED - SLOT
CONFIG_REV = {1: 37, 11: 113, 16: 163}
DIRTY_MARKER = bytes.fromhex('6a' * 16)
BOUNDARIES = (-2 * SLOT, -SLOT - 1, -SLOT, -SLOT + 1, -1, 0, SLOT - 1, SLOT,
              DATED, DATED + 3 * SLOT)
MONEY = {'billing': 'pay_as_you_go', 'kind': 'charged', 'amount_micros': 71,
         'currency': 'USD', 'source': 'synthetic', 'asof': '2024-01-02'}


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def iso_millis(ms):
    return (START + timedelta(milliseconds=ms)).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def request_rows():
    return [
        (7, 'history-paid', DATED, CALLER, ROUTE, 'POST', 'v1/item', 'complete',
         encode(dict(id='redundant-id', started=22, caller_id='redundant-caller',
                     route='redundant-route', caller_name=NAME, tag='tested',
                     app='synthetic', provider='Orchard Meter', provider_id=PROVIDER,
                     revision=19, method='POST', path='/v1/item', status=200,
                     outcome='complete', local_prefix='/fruit/', money=MONEY))),
        (12, 'history-unknown', DATED + SLOT, CALLER, ROUTE, 'GET', '/broken', 'refused', '{not-json'),
        (31, 'history-unspecified', DATED + 2 * SLOT, CALLER, ROUTE, 'POST', '/v1/other', 'complete',
         encode(dict(caller_name=NAME, local_prefix='/fruit/'))),
    ]


def seed(path, version):
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        if version == 1:
            tail = V1
        elif version == 11:
            tail = V11_COMMON + V11_GRANTS
        elif version == 16:
            tail = V11_COMMON + V16_TAIL
        else:
            raise AssertionError(version)
        db.executescript(BASE + tail + f'PRAGMA user_version={version};')
        config = {'routes': []} if version == 1 else {'providers': {}, 'routes': [], 'secrets': None}
        db.execute('INSERT INTO configuration VALUES(1,?,?)', (CONFIG_REV[version], encode(config)))
        db.execute('INSERT INTO callers(id,name,hash,created) VALUES(?,?,?,?)',
                   (CALLER, NAME, 'inert-hash-placeholder', CREATED))
        if version == 1:
            db.execute('INSERT INTO grants VALUES(?,?,?)', (CALLER, ROUTE, 'https://orchard.invalid'))
        else:
            db.execute('UPDATE callers SET created_by=?, external_id=? WHERE id=?',
                       ('fixture-issuer', 'fixture-reference', CALLER))
        db.executemany('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?)', request_rows())
        if version == 11:
            db.executemany('INSERT INTO money_history VALUES(?,?,?,?,?)', [
                (f'date-{i:02d}', ms, CALLER, ROUTE,
                 encode({'Started': iso_millis(ms), 'DeviceID': CALLER, 'Provider': ROUTE,
                         'Money': MONEY, 'revision': 8 + i})) for i, ms in enumerate(BOUNDARIES)
            ])
        if version != 16:
            return None
        current_slot = db.execute("SELECT unixepoch('now')/900").fetchone()[0]
        recent, existing, joint, old = (current_slot - d * DAY_SLOTS for d in (32, 1, 2, 34))
        db.executemany('''INSERT INTO money_rollup VALUES
                          (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', [
            (slot, '' if projection else CALLER, '' if projection else PROVIDER, '', 'USD',
             slot * SLOT + 4, f'date-{i}', '', 71 + i, 1, 0,
             0, 0, 0, 2, 1, 1, 0, 0, 1, 0, 0, 0, projection)
            for i, (slot, projection) in enumerate(((recent, 1), (recent, 0), (existing, 1), (joint, 0), (old, 1)))
        ])
        db.execute('INSERT INTO money_rollup_dirty VALUES(?,?)', (existing, DIRTY_MARKER))
        db.executemany('INSERT INTO spend_renames VALUES(?,?,?)', [(ROUTE, 19, PROVIDER),
                                                                 (ROUTE, 22, 'orchard-renamed')])
        return recent, existing


def rows(db, sql, args=()):
    return db.execute(sql, args).fetchall()


def expect(db, sql, expected, args=()):
    assert rows(db, sql, args) == expected, sql


def open_readonly(path):
    return closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True))


def history_rows(db):
    return [(key, ms, who, route, json.loads(data)) for key, ms, who, route, data in rows(
        db, 'SELECT * FROM money_history ORDER BY request_id')]


def verify_backfill(db):
    backfill = history_rows(db)
    assert [r[:4] for r in backfill] == sorted((r[1], r[2], r[3], r[4]) for r in request_rows())
    paid, unknown, unspecified = [r[4] for r in backfill]
    assert paid == {'Started': iso_millis(DATED), 'DeviceID': CALLER, 'Device': NAME,
                    'App': 'synthetic', 'Provider': 'Orchard Meter', 'tag': 'tested',
                    'Paused': False, 'revision': 19, 'provider_id': PROVIDER, 'Money': MONEY}
    assert unknown['Money']['kind'] == 'unmeasured' and unknown['Money']['billing'] == 'unspecified'
    assert unspecified['Money']['kind'] == unspecified['Money']['billing'] == 'unspecified'
    assert 'amount_micros' not in unknown['Money'] and 'amount_micros' not in unspecified['Money']
    assert unknown['Provider'] == unspecified['Provider'] == ROUTE


def verify_indexes(db):
    expect(db, "SELECT id FROM requests INDEXED BY requests_method WHERE method='POST' ORDER BY seq",
           [('history-paid',), ('history-unspecified',)])
    expect(db, "SELECT id FROM requests INDEXED BY requests_outcome WHERE outcome='refused'",
           [('history-unknown',)])
    path_filter = '''SELECT id FROM requests INDEXED BY requests_paths
                      WHERE (CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END)=?
                      AND (COALESCE(CASE WHEN json_valid(data) THEN json_extract(data,'$.local_prefix') END,'')
                           ||ltrim(path,'/'))=?'''
    expect(db, path_filter, [('history-paid',)], ('/v1/item', '/fruit/v1/item'))
    expect(db, path_filter, [('history-unknown',)], ('/broken', 'broken'))
    plan = rows(db, 'EXPLAIN QUERY PLAN ' + path_filter, ('/v1/item', '/fruit/v1/item'))
    assert any('SEARCH' in detail and 'requests_paths' in detail and detail.count('<expr>=?') == 2
               for _, _, _, detail in plan), plan
    expect(db, "SELECT [unique],partial FROM pragma_index_list('callers') WHERE name='callers_external_id'",
           [(1, 1)])


def verify(path, version, context):
    with open_readonly(path) as db:
        expect(db, 'PRAGMA user_version', [(17,)])
        expect(db, 'PRAGMA integrity_check', [('ok',)])
        expect(db, 'PRAGMA foreign_key_check', [])
        expect(db, 'SELECT revision FROM configuration', [(CONFIG_REV[version],)])
        identity = ('', '') if version == 1 else ('fixture-issuer', 'fixture-reference')
        expect(db, 'SELECT id,name,created,revoked,created_by,external_id FROM callers',
               [(CALLER, NAME, CREATED, 0, *identity)])
        expect(db, 'SELECT * FROM grants', [])  # v1 origin-only scope is intentionally discarded.
        expect(db, 'SELECT * FROM requests ORDER BY seq', request_rows())
        verify_indexes(db)
        if version == 1:
            verify_backfill(db)
            dirty = [DATED // SLOT + delta for delta in range(3)]
        elif version == 11:
            assert [(r[1], r[4]['revision']) for r in history_rows(db)] == [
                (ms, 8 + i) for i, ms in enumerate(BOUNDARIES)]
            dirty = [-2, -1, 0, 1, DATED // SLOT, DATED // SLOT + 3]
        else:
            recent, existing = context
            dirty = [recent, existing]
            expect(db, 'SELECT revision FROM money_rollup_dirty WHERE slot=?', [(DIRTY_MARKER,)], (existing,))
            expect(db, 'SELECT projection,first_id,cost,tokens FROM money_rollup ORDER BY first_id',
                   [(proj, f'date-{i}', 71 + i, 2) for i, proj in enumerate((1, 0, 1, 0, 1))])
            expect(db, 'SELECT through_revision,provider FROM spend_renames ORDER BY through_revision',
                   [(19, PROVIDER), (22, 'orchard-renamed')])
        expect(db, 'SELECT slot,typeof(revision),length(revision) FROM money_rollup_dirty ORDER BY slot',
               [(slot, 'blob', 16) for slot in dirty])
        expect(db, 'SELECT * FROM spend_rollup', [])  # v17 does not do runtime aggregation.
        if version < 16:
            expect(db, 'SELECT * FROM money_rollup', [])  # v12 registers dirty v12 slots, not aggregates.
        # Compare exact persisted facts, with JSON parsed and generated dirty IDs normalized.
        facts = {}
        for table in ('callers', 'grants', 'requests', 'money_settings', 'money_rollup', 'spend_renames', 'spend_rollup'):
            facts[table] = rows(db, f'SELECT * FROM {table} ORDER BY 1,2')
        facts['configuration'] = json.loads(db.execute('SELECT data FROM configuration').fetchone()[0])
        facts['money_history'] = history_rows(db)
        facts['dirty'] = rows(db, 'SELECT slot,typeof(revision),length(revision) FROM money_rollup_dirty ORDER BY slot')
        facts['index_info'] = {name: rows(db, 'SELECT * FROM pragma_index_xinfo(?)', (name,)) for name in (
            'requests_method', 'requests_outcome', 'requests_paths', 'callers_external_id', 'money_history_started')}
        return facts


def verify_trigger_writes(path):
    # Work on the disposable destination only. A cross-slot move marks both
    # slots, even if the old one was clean, and deletion replaces the token.
    with closing(sqlite3.connect(path)) as db:
        try:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM money_rollup_dirty')
            db.execute("INSERT INTO money_history VALUES('post-upgrade', ?, ?, ?, '{}')",
                       (-SLOT + 1, CALLER, ROUTE))
            expect(db, 'SELECT slot,length(revision) FROM money_rollup_dirty', [(0, 16)])
            first = db.execute('SELECT revision FROM money_rollup_dirty').fetchone()[0]
            db.execute("UPDATE money_history SET started=? WHERE request_id='post-upgrade'", (2 * SLOT,))
            expect(db, 'SELECT slot,length(revision) FROM money_rollup_dirty ORDER BY slot', [(0, 16), (2, 16)])
            assert db.execute('SELECT revision FROM money_rollup_dirty WHERE slot=0').fetchone()[0] != first
            moved = db.execute('SELECT revision FROM money_rollup_dirty WHERE slot=2').fetchone()[0]
            db.execute("DELETE FROM money_history WHERE request_id='post-upgrade'")
            assert db.execute('SELECT revision FROM money_rollup_dirty WHERE slot=2').fetchone()[0] != moved
        finally:
            db.rollback()


def run_oracle(cli, helper, source, target):
    shutil.copyfile(source, target)
    target.chmod(0o600)
    timeout = min(8, cli.deadline - time.monotonic())
    assert timeout > 0, 'fixture exceeded wall-clock budget'
    result = subprocess.run([helper, 'proxy', target], cwd=cli.cwd, env=cli.env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0, ('pinned oracle failed', result.stderr)


def check(binary, helper=None):
    with isolated_root() as tmp:
        cli = IsolatedCLI(binary, Path(tmp))
        if helper is not None:
            assert helper.is_absolute() and helper.is_file(), 'use an absolute pinned helper path'
            assert hashlib.sha256(helper.read_bytes()).hexdigest() == (
                'b7125e815b99ed8a0722e1a58777730f439a92dfa778230ce4fd52f0c1ad8d47'
            ), 'incorrect offline oracle'
        inputs = cli.root / 'inputs'
        inputs.mkdir(mode=0o700)
        for version in (1, 11, 16):
            source = inputs / f'proxy-v{version}.db'
            dest = cli.root / f'native-v{version}.db'
            context = seed(source, version)
            original = snapshot(source)
            cli.run('db', 'migrate', 'proxy', source, dest)
            cli.run('db', 'check', 'proxy', dest)
            assert snapshot(source) == original
            native = verify(dest, version, context)
            verify_trigger_writes(dest)
            if helper is not None:
                target = cli.root / f'oracle-v{version}.db'
                run_oracle(cli, helper, source, target)
                go = verify(target, version, context)
                assert native.keys() == go.keys()
                assert all(native[k] == go[k] for k in native), [k for k in native if native[k] != go[k]]
                assert snapshot(source) == original
    print('PASS populated proxy v1/v11/v16 history, revisions, indexes and timeline' +
          (' (pinned Go differential matched)' if helper is not None else ' (CLI only)'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, help='absolute candidate executable path')
    parser.add_argument('--go-helper', type=Path, help='optional absolute pinned Go helper path (test only)')
    args = parser.parse_args()
    check(args.binary, args.go_helper)
