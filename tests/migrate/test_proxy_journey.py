"""Real CLI-only migrations of private populated proxy v1, v2 and v4 stores."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

from session_schema_fixture import IsolatedCLI, isolated_root, snapshot
from proxy_schema_fixture import (
    CALLERS, CONFIG_REVISION, FROZEN_MONEY, PAYG, ROUTE, ROUTE_CONFIG, SCOPED_GRANTS,
    SETTINGS, USAGE, requests, seed,
)


def verify_money(db, version):
    assert json.loads(db.execute('SELECT data FROM money_settings WHERE id=1').fetchone()[0]) == (
        SETTINGS if version == 4 else {})
    indexed_evidence = db.execute('SELECT request_id,started,caller,route,data FROM money_history ORDER BY started').fetchall()
    expected = [(rid, started, caller, route) for _, rid, started, caller, route, *_ in requests(version)]
    assert [row[:4] for row in indexed_evidence] == expected
    history = {row[0]: json.loads(row[4]) for row in indexed_evidence}
    if version == 4:
        assert history == {'meter': FROZEN_MONEY}
    else:
        assert history['default'] == {
            'Started': '1970-01-01T00:15:00.123Z', 'DeviceID': 'retired',
            'Device': 'Verger 雪', 'App': '', 'Provider': ROUTE, 'Paused': False,
            'Money': {'billing': 'unspecified', 'kind': 'unspecified',
                      'reason': 'Recorded before billing was configured.'},
        }
        assert history['malformed'] == {
            'Started': '1970-01-01T00:30:00Z', 'DeviceID': 'gardener',
            'Device': '', 'App': '', 'Provider': ROUTE, 'Paused': False,
            'Money': {'billing': 'unspecified', 'kind': 'unmeasured',
                      'reason': 'In flight or outcome unknown; usage and any provider charge are not yet known.'},
        }
        assert history['meter'] == {
            'Started': '1970-01-01T00:45:00Z', 'DeviceID': 'gardener',
            'Device': 'Orchard volunteer', 'tag': 'test', 'App': 'orchard-client',
            'Provider': 'Historical orchard label', 'Paused': False, 'revision': 12,
            'provider_id': 'historical-orchard', 'unmetered': True, 'Money': PAYG, 'usage': USAGE,
        }
        assert history['token-count']['Money'] == PAYG
        assert history['token-count']['revision'] == 13
        assert 'unmetered' not in history['token-count']
        assert history['page-128']['Money'] == history['default']['Money']
    dirty = db.execute('SELECT slot,typeof(revision),length(revision) FROM money_rollup_dirty ORDER BY slot').fetchall()
    assert dirty == [(slot, 'blob', 16) for slot in ([3] if version == 4 else [1, 2, 3, 4])]
    assert not db.execute('SELECT 1 FROM spend_rollup').fetchall()


def verify_indexes(db, version):
    assert db.execute("SELECT name,[unique],partial FROM pragma_index_list('callers') "
                      "WHERE name='callers_external_id'").fetchall() == [('callers_external_id', 1, 1)]
    assert db.execute("SELECT name FROM pragma_index_info('callers_external_id')").fetchall() == [('external_id',)]
    normalized = "CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END"
    projected = "COALESCE(CASE WHEN json_valid(data) THEN json_extract(data,'$.local_prefix') END,'')||ltrim(path,'/')"
    # Query the actual indexes on upgraded rows, including the malformed JSON row.
    assert db.execute("SELECT id FROM requests INDEXED BY requests_method WHERE method='POST' ORDER BY seq").fetchall() == (
        [('meter',)] if version == 4 else [('meter',), ('token-count',)])
    assert db.execute("SELECT id FROM requests INDEXED BY requests_outcome WHERE outcome='failed'").fetchall() == (
        [] if version == 4 else [('malformed',)])
    assert db.execute(f'SELECT id,{projected} FROM requests INDEXED BY requests_paths '
                      f'WHERE ({normalized})=?', ('/models',)).fetchall() == (
        [] if version == 4 else [('default', '/orchard/models')])
    assert db.execute(f'SELECT id,{projected} FROM requests INDEXED BY requests_paths '
                      f'WHERE ({normalized})=?', ('/broken',)).fetchall() == (
        [] if version == 4 else [('malformed', 'broken')])
    expected_seq = max(row[0] for row in requests(version))
    assert db.execute("SELECT seq FROM sqlite_sequence WHERE name='requests'").fetchall() == [(expected_seq,)]


def verify(dest, version):
    with closing(sqlite3.connect(dest.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        assert db.execute('PRAGMA user_version').fetchall() == [(17,)]
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert not db.execute("SELECT name FROM sqlite_schema WHERE name IN "
                              "('connect_requests','connect_managed','connect_requests_peer','claude_vault')").fetchall()
        assert not db.execute('SELECT 1 FROM claude_shared_enrollment').fetchall()
        assert not db.execute('SELECT 1 FROM admin_keys').fetchall()
        assert db.execute('SELECT * FROM callers ORDER BY id').fetchall() == [row + ('', '') for row in CALLERS]
        assert db.execute("SELECT name FROM pragma_table_info('grants') ORDER BY cid").fetchall() == [
            ('caller',), ('route',), ('authority',), ('client_values',)]
        expected_grants = [] if version == 1 else [row + ('{}',) for row in SCOPED_GRANTS]
        assert db.execute('SELECT caller,route,authority,client_values FROM grants ORDER BY caller').fetchall() == expected_grants
        revision, config = db.execute('SELECT revision,data FROM configuration WHERE id=1').fetchone()
        assert revision == CONFIG_REVISION
        assert json.loads(config) == {'routes': [{**ROUTE_CONFIG, 'provider': ROUTE}],
                                      'providers': {ROUTE: {'label': ROUTE}}, 'secrets': None}
        assert db.execute('SELECT * FROM requests ORDER BY seq').fetchall() == requests(version)
        verify_money(db, version)
        verify_indexes(db, version)


def journey(binary):
    with isolated_root() as tmp:
        cli = IsolatedCLI(binary, Path(tmp))
        for version in (1, 2, 4):
            source_dir = cli.root / f'source-{version}'
            output_dir = cli.root / f'output-{version}'
            source_dir.mkdir(mode=0o700)
            output_dir.mkdir(mode=0o700)
            source, dest = source_dir / 'vintage.db', output_dir / 'upgraded.db'
            seed(source, version)
            before = snapshot(source)
            assert before[-1] == ['vintage.db']
            assert cli.run('db', 'migrate', 'proxy', source, dest).strip() == 'proxy schema v17 OK'
            after = snapshot(dest)
            assert dest.stat().st_mode & 0o777 == 0o600 and dest.stat().st_nlink == 1
            assert after[:2] != before[:2] and after[-1] == ['upgraded.db']
            verify(dest, version)
            assert cli.run('db', 'check', 'proxy', dest).strip() == 'proxy schema v17 OK'
            assert snapshot(dest) == after
            assert snapshot(source) == before
            assert list(cli.binary.parent.iterdir()) == [cli.binary]
            print(f'PASS proxy v{version}→v17: grant policy, history and indexes; original unchanged', flush=True)


if __name__ == '__main__':
    journey(sys.argv[1])
