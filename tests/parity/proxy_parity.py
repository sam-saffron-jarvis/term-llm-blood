#!/usr/bin/env python3
"""Compare direct offline upgrades from identical pinned proxy vintages.

Usage: python3 -B tests/parity/proxy_parity.py ABS_BINARY go|previous|current
The pinned synthetic corpus must be in ../dbref/corpus relative to the stage.
Go mode uses the pinned offline migrator, not ABS_BINARY (the Go CLI).
Set PROXY_GO_MIGRATOR to its absolute path, or use the campaign default
ABS_BINARY.resolve().parent / 'accepted/previous/term-llm-db-migrate'.
Neither Blood mode reads this override or installs any helper.
"""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile


CORPUS = Path(__file__).resolve().parents[3] / 'dbref' / 'corpus'
VINTAGES = {
    1: 'fbf69c32a30ecaadf4af451f3decb0acaeeef5900aeb9221fab9bee4019a7068',
    7: '35c73c337725ef4188512af0b287b5d1940f43e25a9be0a549b6e142d9c00bbb',
}
GO_PIN = 'b7125e815b99ed8a0722e1a58777730f439a92dfa778230ce4fd52f0c1ad8d47'
# Observed from the pinned Go executable in 'go' mode, not from Blood.
GO_CONTENT = {
    1: '5f3c68fde500929f43163012c6919b7ed1c51d94a84740238131bc971de49d87',
    7: 'b94cbf4c11bba4deb701c53b9a830980095079d28fe957a58760022a58d632ac',
}
AUTHORITY = 'opaque-fixture-authority'
OPAQUE = 'noncredential-fixture-value'
PRESERVED_ACCOUNT = '{"credentials":{"mode":"shared_vault"},"claude_shared_id":"fixture-existing"}'
OLD_ACCOUNT = '{"refresh":"noncredential","claude_shared_cipher":"opaque","identity_version":4,"fixture":17}'
HISTORY = '{"route":"claude-code","provider":"claude-code","local_prefix":"/claude-code/"}'
STARTED = 1720000000123
SLOT = STARTED // 900000


def rows(db, sql, params=()):
    return db.execute(sql, params).fetchall()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def quiet(path):
    return not any(os.path.lexists(f'{path}{suffix}') for suffix in ('-wal', '-shm', '-journal'))


def populate_v7(path):
    # A pinned Go profile match used only as stored JSON; neither driver starts
    # a proxy or contacts any upstream. Legacy credential fields are inert.
    legacy = {'routes': [{'name': 'claude-code', 'local_prefix': '/claude-code/',
                          'upstream': 'https://api.anthropic.com', 'account': 'plan', 'enabled': True}]}
    money = {'rates': [{'provider': 'claude-code', 'model': 'synthetic', 'currency': 'USD',
                        'tier': 'default', 'source': 'operator', 'asof': '2026-11-20',
                        'input_micros_per_million': 1, 'output_micros_per_million': 2}]}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('UPDATE configuration SET revision=41,data=? WHERE id=1', (json.dumps(legacy),))
        db.execute('UPDATE money_settings SET data=? WHERE id=1', (json.dumps(money),))
        db.executemany('INSERT INTO accounts VALUES(?,?,?,?,?,?,?)', [
            ('plan', 'claude-code', 'active', 19, 1000, 7, OLD_ACCOUNT),
            ('ready', 'agy-bin', 'active', 23, 2000, 9, PRESERVED_ACCOUNT),
        ])
        db.execute("INSERT INTO grants VALUES('fixture','claude-code',?)", (AUTHORITY,))
        db.execute("INSERT INTO claude_shared_enrollment VALUES('plan','fixture','claude-code',?,1000,1)",
                   (AUTHORITY,))
        db.execute("INSERT INTO secrets VALUES('inert','https://fixture.invalid',?)", (OPAQUE,))
        db.execute("""INSERT INTO requests(seq,id,started,caller,route,method,path,outcome,data)
                      VALUES(27,'sample',?,'fixture','claude-code','POST','v1/messages','ok',?)""",
                   (STARTED, HISTORY))
        db.execute("INSERT INTO money_history VALUES('sample',?,'fixture','claude-code',?)", (STARTED, HISTORY))


def verify_v7(db):
    assert rows(db, 'SELECT caller,route,authority,client_values FROM grants') == [
        ('fixture', 'claude-bin', AUTHORITY, '{}'),
    ], 'scoped grant should move without changes to authority or new values'
    assert rows(db, 'SELECT * FROM claude_shared_enrollment') == [
        ('plan', 'fixture', 'claude-bin', AUTHORITY, 1000, 1),
    ], 'pending enrollment should retain its authority and reservation'
    assert rows(db, 'SELECT * FROM secrets') == [('inert', OPAQUE)], 'opaque row should retain value, not origin'
    accounts = rows(db, 'SELECT * FROM accounts ORDER BY name')
    assert len(accounts) == 2 and accounts[0][:-1] == ('plan', 'claude-bin', 'needs_login', 20, 0, 7)
    assert accounts[1] == ('ready', 'agy-bin', 'active', 23, 2000, 9, PRESERVED_ACCOUNT)
    account = json.loads(accounts[0][-1])
    # The fresh slot identity is deliberately nondeterministic in both engines.
    assert re.fullmatch(r'ns_[0-9a-f]{64}', account.pop('claude_shared_id', ''))
    assert account == {'credentials': {'mode': 'shared_vault'}, 'identity_version': 5, 'fixture': 17}
    assert rows(db, "SELECT name FROM sqlite_schema WHERE name='claude_vault'") == []

    [(revision, config)] = rows(db, 'SELECT revision,data FROM configuration')
    assert revision == 41, 'offline migration did not activate a new revision'
    config = json.loads(config)
    assert config['routes'] == [{'name': 'claude-bin', 'provider': 'claude-bin', 'profile': 'claude-bin',
                                 'local_prefix': '/claude-bin/', 'upstream': 'https://api.anthropic.com',
                                 'account': 'plan', 'enabled': True}]
    assert config['providers'] == {'claude-bin': {'label': 'Claude Code'}}
    assert rows(db, "SELECT json_extract(data,'$.rates[0].provider'), "
                    "json_extract(data,'$.rates[0].output_micros_per_million') FROM money_settings") == [
        ('claude-bin', 2),
    ]
    assert rows(db, '''SELECT seq,id,started,caller,route,method,path,outcome,data
                       FROM requests INDEXED BY requests_paths
                       WHERE (CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END)='/v1/messages' ''') == [
        (27, 'sample', STARTED, 'fixture', 'claude-code', 'POST', 'v1/messages', 'ok', HISTORY),
    ], 'the rebuilt path index should return frozen request evidence'
    assert rows(db, 'SELECT * FROM money_history') == [('sample', STARTED, 'fixture', 'claude-code', HISTORY)]
    assert rows(db, 'SELECT * FROM sqlite_sequence') == [('requests', 27)]
    assert rows(db, 'SELECT * FROM spend_rollup') == []

    [(slot, revision)] = rows(db, 'SELECT slot,revision FROM money_rollup_dirty')
    assert slot == SLOT and isinstance(revision, bytes) and len(revision) == 16
    db.execute("UPDATE money_history SET started=started+900000 WHERE request_id='sample'")
    dirty = rows(db, 'SELECT slot,revision FROM money_rollup_dirty ORDER BY slot')
    assert [key for key, _ in dirty] == [SLOT, SLOT + 1]
    assert dirty[0][1] != revision
    db.execute("DELETE FROM money_history WHERE request_id='sample'")
    assert rows(db, 'SELECT slot FROM money_rollup_dirty ORDER BY slot') == [(SLOT,), (SLOT + 1,)]
    assert rows(db, 'SELECT revision FROM money_rollup_dirty WHERE slot=?', (SLOT + 1,)) != [(dirty[1][1],)]
    db.rollback()


def logical_digest(db, version):
    # Compare all table rows, including sqlite_sequence. Only the columns
    # actually rewritten as JSON are decoded; retained blobs/text stay exact.
    # Replaced random values were already checked above for shape and effects.
    tables = rows(db, "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")
    content = []
    for (table,) in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        encoded = []
        for row in rows(db, f'SELECT * FROM main.{quoted}'):
            row = list(row)
            if table == 'configuration' or (version == 7 and table == 'money_settings'):
                row[-1] = json.loads(row[-1])
            elif table == 'accounts' and row[0] == 'plan':
                row[-1] = json.loads(row[-1])
                row[-1]['claude_shared_id'] = '<fresh identity>'
            elif table == 'money_rollup_dirty':
                row[-1] = '<fresh revision>'
            # Distinguish SQLite blob bytes from text and preserve row multiplicity.
            encoded.append(json.dumps(row, sort_keys=True, separators=(',', ':'),
                                      default=lambda blob: {'<blob>': blob.hex()}))
        content.append((table, sorted(encoded)))
    return hashlib.sha256(json.dumps(content, separators=(',', ':')).encode()).hexdigest()


def verify_result(path, version):
    with closing(sqlite3.connect(path)) as db:
        assert rows(db, 'PRAGMA integrity_check') == [('ok',)]
        assert rows(db, 'PRAGMA foreign_key_check') == []
        assert rows(db, 'PRAGMA user_version') == [(17,)]
        assert rows(db, 'SELECT id,name,hash,created,revoked,created_by,external_id FROM callers') == [
            ('fixture', 'example', 'noncredential', 100, 0, '', ''),
        ], 'caller identity should stay intact'
        if version == 1:
            assert rows(db, 'SELECT caller,route,authority,client_values FROM grants') == [], \
                'origin-only grants must not survive as authority grants'
        else:
            verify_v7(db)
        return logical_digest(db, version)


def executable(path):
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def drives(binary, mode, oracle):
    with tempfile.TemporaryDirectory(prefix='parity-') as tmp:
        root = Path(tmp)
        home, bindir = (root / name for name in ('home', 'bin'))
        for directory in home, bindir:
            directory.mkdir(mode=0o700)
        env = dict(PATH=str(bindir), HOME=str(home), XDG_CONFIG_HOME=str(home / 'config'),
                   XDG_DATA_HOME=str(home / 'data'), XDG_CACHE_HOME=str(home / 'cache'),
                   XDG_STATE_HOME=str(home / 'state'), XDG_RUNTIME_DIR=str(home), TMPDIR=str(root),
                   TERM_LLM_SKIP_UPDATE_CHECK='1', TERM_LLM_OFFLINE='1', GOMAXPROCS='2', LC_ALL='C', TZ='UTC')
        if mode != 'go':
            cli = bindir / 'term-llm'
            shutil.copy2(binary, cli)
            assert list(bindir.iterdir()) == [cli], 'test must use only the Blood CLI'

        for version, pinned_digest in VINTAGES.items():
            work = root / f'v{version}'
            work.mkdir(mode=0o700)
            vintage = CORPUS / f'proxy{version}'
            assert quiet(vintage) and digest(vintage) == pinned_digest, 'unexpected pinned corpus bytes'
            source, result = work / 'source.sqlite', work / 'result.sqlite'
            shutil.copyfile(vintage, source)
            source.chmod(0o600)
            if version == 7:
                populate_v7(source)
            before = source.read_bytes()
            source_info = source.stat()
            assert quiet(source)

            def run(*args):
                return subprocess.run(args, cwd=work, env=env, timeout=12, stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True)

            if mode == 'go':
                # The oracle only upgrades its own unpublished private operand.
                shutil.copy2(source, result)
                proc = run(oracle, 'proxy', result)
            else:
                proc = run(cli, 'db', 'migrate', 'proxy', source, result)
            assert source.read_bytes() == before and quiet(source), 'input was modified'
            assert source.stat().st_ino == source_info.st_ino and source.stat().st_mtime_ns == source_info.st_mtime_ns
            seed = hashlib.sha256(before).hexdigest()
            if mode == 'previous':
                assert proc.returncode > 0 and 'migration refused' in proc.stderr, (proc.stdout, proc.stderr)
                assert set(work.iterdir()) == {source} and quiet(result), 'refusal left output or scratch'
                print(f'OK previous: proxy v{version} refused without helper; source={seed}')
                continue
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
            assert stat.S_IMODE(result.stat().st_mode) == 0o600 and quiet(result)
            assert set(work.iterdir()) == {source, result}, 'migration left unexpected scratch files'
            if mode == 'current':
                checked = run(cli, 'db', 'check', 'proxy', result)
                assert checked.returncode == 0 and 'v17 OK' in checked.stdout, (checked.stdout, checked.stderr)
            logical = verify_result(result, version)
            assert logical == GO_CONTENT[version], f'proxy v{version}: logical content differs from pinned Go ({logical})'
            assert quiet(result), 'verification left a sidecar'
            print(f'OK {mode}: proxy v{version}->17 verified; source={seed}; content={logical}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not executable(args.binary):
        parser.error('binary must be an absolute path to an existing executable')
    oracle = None
    if args.mode == 'go':
        default = args.binary.resolve().parent / 'accepted/previous/term-llm-db-migrate'
        oracle = Path(os.environ.get('PROXY_GO_MIGRATOR', default))
        if not executable(oracle) or digest(oracle) != GO_PIN:
            parser.error('PROXY_GO_MIGRATOR must identify the pinned absolute offline migration executable')
    drives(args.binary.resolve(), args.mode, oracle)
