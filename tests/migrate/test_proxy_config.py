"""Native proxy migration with populated provider state, no helper or network.

The v8 schema is from Go 721c9686's proxySchemaV8 and its referenced constants.
The v9/v11 fixtures apply only the historical DDL changes to that schema, then
seed independent operator state. All rows and credential placeholders are inert.
"""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from session_schema_fixture import IsolatedCLI, snapshot


BASE_SCHEMA = """
CREATE TABLE configuration (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE callers (id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL, created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created_by TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '');
CREATE TABLE grants (caller TEXT NOT NULL, route TEXT NOT NULL, authority TEXT NOT NULL, PRIMARY KEY(caller,route));
CREATE TABLE requests (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, started INTEGER NOT NULL, caller TEXT NOT NULL, route TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, outcome TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX requests_time ON requests(started,seq);
CREATE INDEX requests_caller ON requests(caller,seq);
CREATE INDEX requests_route ON requests(route,seq);
CREATE TABLE accounts (name TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, generation INTEGER NOT NULL, expires INTEGER NOT NULL, updated INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE money_history(request_id TEXT PRIMARY KEY,started INTEGER NOT NULL,caller TEXT NOT NULL,route TEXT NOT NULL,data TEXT NOT NULL);
CREATE INDEX money_history_started ON money_history(started,request_id);
CREATE TABLE money_settings(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);
CREATE UNIQUE INDEX callers_external_id ON callers(external_id) WHERE external_id != '' AND revoked = 0;
CREATE TABLE admin_keys (id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL, created INTEGER NOT NULL, last_used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE claude_shared_enrollment (account TEXT PRIMARY KEY, caller TEXT NOT NULL, route TEXT NOT NULL, authority TEXT NOT NULL, expires INTEGER NOT NULL, reserved INTEGER NOT NULL DEFAULT 0);
"""
V10_INDEXES = """
CREATE INDEX requests_method ON requests(method);
CREATE INDEX requests_outcome ON requests(outcome);
CREATE INDEX requests_paths ON requests(
 (CASE WHEN substr(path,1,1)='/' THEN path ELSE '/'||path END),
 (COALESCE(CASE WHEN json_valid(data) THEN json_extract(data,'$.local_prefix') END,'')||ltrim(path,'/'))
);
"""

PLACEHOLDER = 'opaque-fixture-marker'
ACCOUNT_DATA = '{"credentials":{"mode":"shared_vault"},"claude_shared_id":"fictional-slot"}'
STARTED = 1704153600123
REQUEST_DATA = '{"route":"claude-code", "provider":"claude-code", "local_prefix":"/claude-code/"}'
HISTORY_DATA = ('{"Provider":"Frozen label", "provider_id":"claude-code", "revision":12, '
                '"Money":{"kind":"charged","billing":"pay_as_you_go","currency":"USD",'
                '"amount_micros":13,"source":"fixture","asof":"2024-01-02"}}')
RATE = {'provider': 'claude-code', 'model': 'fixture-model', 'tier': 'default', 'currency': 'USD',
        'source': 'operator', 'asof': '2024-01-02', 'input_micros_per_million': 1,
        'output_micros_per_million': 2}
OTHER_RATE = dict(RATE, provider='catalog', model='other-fixture')
MONEY = {'timezone': 'UTC', 'rates': [RATE, OTHER_RATE]}
MOVED_MONEY = dict(MONEY, rates=[dict(RATE, provider='claude-bin'), OTHER_RATE])


WORK_HINT = {'type': 'openai_compatible', 'model': 'fixture-model', 'use_websocket': False,
             'model_map': {'Short': 'fixture-model'}}
V8 = {
    'routes': [
        {'name': 'custom-read', 'provider': 'work', 'local_prefix': '/custom/',
         'upstream': 'https://route.invalid/base', 'enabled': False, 'allow': ['GET =/v1/models'],
         'set_headers': {'X-Fixture': {'secret': 'fixture-key', 'prefix': 'Fixture '}},
         'rules': [{'path_prefix': '/detail/', 'upstream': 'https://child.invalid',
                    'allow': ['POST /entries'], 'set_headers': {'X-Detail': {'value': PLACEHOLDER}}}]},
        {'name': 'openai', 'upstream': 'srv://unused.invalid', 'enabled': False},
        {'name': 'chatgpt-backend', 'upstream': 'https://chatgpt.com/backend-api', 'account': 'usage-slot'},
        {'name': 'chatgpt', 'upstream': 'https://chatgpt.com/backend-api/codex', 'account': 'usage-slot'},
        {'name': 'claude-code', 'local_prefix': '/claude-code/', 'upstream': 'https://route.invalid',
         'account': 'primary-slot'},
        {'name': 'claude-code-2', 'local_prefix': '/alternate/', 'upstream': 'https://alt.invalid',
         'account': 'secondary-slot'},
    ],
    'providers': {'work': WORK_HINT, 'custom-read': WORK_HINT, 'unused-empty-hint': {},
                  'chatgpt-backend': {'model': 'companion-fixture-model'}},
    'secrets': {'fixture-key': {'stored': 'fixture-key', 'origin': 'https://route.invalid:443'}},
    'defaults': {'chat': 'openai'},
    'money': MONEY,
    'strip_request_headers': ['X-Legacy'],
}

# A customized label, an exact default on a named alias, a lookalike unprofiled
# provider, and a companion profile under a different provider ID.
V9 = {
    'routes': [{'name': name, 'provider': owner, 'profile': profile, 'enabled': False}
               for name, owner, profile in (('alias', 'alias', 'openai'), ('work', 'work', 'grok'),
                                            ('side', 'local-plan', 'chatgpt-backend'),
                                            ('primary', 'local-plan', 'chatgpt'),
                                            ('code', 'code', 'opencode-go'))]
              + [{'name': 'lookalike', 'provider': 'lookalike', 'upstream': 'https://api.openai.com/v1'}],
    'providers': {
        'alias': {'label': 'OpenAI API', 'client': {'model': 'fixture-model'},
                  'spend_limit': {'period': 'day', 'limit_micros': 1000}},
        'work': {'label': 'Grok plan (work)'},
        'local-plan': {'label': 'ChatGPT plan usage and dictation'},
        'code': {'label': 'OpenCode Go plan'},
        'lookalike': {'label': 'OpenAI API'},
    },
    'defaults': {'chat': 'alias'},
    'secrets': {'fixture-key': {'stored': 'fixture-key'}},
}


def expected_config(version):
    if version != 8:
        want = deepcopy(V9)
        if version == 9:
            want['providers']['alias']['label'] = 'OpenAI'
            want['providers']['local-plan']['label'] = 'ChatGPT Usage & Dictation'
        return want

    want = deepcopy(V8)
    del want['defaults']
    del want['secrets']['fixture-key']['origin']
    want['money'] = MOVED_MONEY
    routes = want['routes']
    routes[1].update(provider='openai', profile='openai', local_prefix='')
    routes[2].update(provider='chatgpt', profile='chatgpt-backend', local_prefix='')
    routes[3].update(provider='chatgpt', profile='chatgpt', local_prefix='')
    routes[4].update(name='claude-bin', provider='claude-bin', profile='claude-bin', local_prefix='/claude-bin/')
    routes[5].update(provider='claude-code-2', profile='claude-bin')
    want['providers'] = {
        'work': {'label': 'custom-read', 'client': WORK_HINT},
        'openai': {'label': 'openai'},  # Name-only profile matching did not supply a v8 preset label.
        'chatgpt': {'label': 'ChatGPT', 'client': {'model': 'companion-fixture-model'}},
        'claude-bin': {'label': 'Claude Code'},
        'claude-code-2': {'label': 'Claude Code'},
    }
    return want


def seed(path, version, reject=None):
    assert version in (8, 9, 11)
    document = deepcopy(V8 if version == 8 else V9)
    money = deepcopy(MONEY if version == 8 else MOVED_MONEY)
    if reject == 'group-collision':
        document['routes'].append({'name': 'work'})
    elif reject == 'hint-conflict':
        document['providers']['custom-read'] = dict(WORK_HINT, model='different-model')
    elif reject == 'wildcard-rule':
        document['routes'][0]['rules'][0]['allow'] = ['POST /entries/*']
    elif reject == 'invalid-allow':
        document['routes'][0]['allow'] = ['BOGUS']
    elif reject == 'rate-collision':
        money['rates'].append(dict(RATE, provider='claude-bin'))
    elif reject == 'rename-collision':
        document['routes'].append({'name': 'occupied', 'local_prefix': '/claude-bin/'})

    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        cols = 'origin TEXT NOT NULL, ' if version == 8 else ''
        db.executescript(BASE_SCHEMA + f'CREATE TABLE secrets (name TEXT PRIMARY KEY, {cols}value TEXT NOT NULL);'
                         + (V10_INDEXES if version == 11 else '') + f'PRAGMA user_version={version};')
        db.execute('INSERT INTO configuration VALUES(1, 53, ?)', (json.dumps(document),))
        db.execute('INSERT INTO money_settings VALUES(1, ?)', (json.dumps(money),))
        if version == 8:
            db.execute("INSERT INTO secrets VALUES('fixture-key','https://route.invalid:443',?)", (PLACEHOLDER,))
        else:
            db.execute("INSERT INTO secrets VALUES('fixture-key',?)", (PLACEHOLDER,))
        db.execute("INSERT INTO callers VALUES('reader','Reader','opaque-digest',1,0,'','')")
        live_route = 'claude-code' if version == 8 else 'alias'
        db.execute("INSERT INTO grants VALUES('reader',?,'exact-scope')", (live_route,))
        db.execute("INSERT INTO grants VALUES('reader','custom-read','other-scope')")
        if reject == 'grant-conflict':
            db.execute("INSERT INTO grants VALUES('reader','claude-bin','other-authority')")
        db.execute("INSERT INTO claude_shared_enrollment VALUES('primary-slot','reader',?,'exact-scope',99,1)",
                   (live_route,))
        for name in ('primary-slot', 'secondary-slot'):
            db.execute("INSERT INTO accounts VALUES(?,?,'needs_login',7,0,3,?)",
                       (name, 'claude-code' if version == 8 else 'claude-bin', ACCOUNT_DATA))
        db.execute("INSERT INTO accounts VALUES('usage-slot','chatgpt','needs_login',1,0,1,'{}')")
        db.execute("INSERT INTO requests VALUES(12,'request',?,'reader','claude-code','GET','/models','ok',?)",
                   (STARTED, REQUEST_DATA))
        db.execute("INSERT INTO money_history VALUES('request',?,'reader','claude-code',?)", (STARTED, HISTORY_DATA))


def assert_upgraded(path, version):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        def rows(sql):
            return db.execute(sql).fetchall()

        assert rows('PRAGMA user_version') == [(17,)]
        assert rows('PRAGMA integrity_check') == [('ok',)]
        (revision, raw), = rows('SELECT revision,data FROM configuration')
        assert revision == 53 and json.loads(raw) == expected_config(version), f'unexpected v{version} config'
        assert rows('SELECT * FROM secrets') == [('fixture-key', PLACEHOLDER)]
        assert rows('SELECT * FROM callers') == [('reader', 'Reader', 'opaque-digest', 1, 0, '', '')]
        live_route = 'claude-bin' if version == 8 else 'alias'
        assert rows('SELECT * FROM grants ORDER BY route') == [('reader', live_route, 'exact-scope', '{}'),
                                                              ('reader', 'custom-read', 'other-scope', '{}')]
        assert rows('SELECT * FROM claude_shared_enrollment') == [('primary-slot', 'reader', live_route,
                                                                  'exact-scope', 99, 1)]
        assert rows('SELECT * FROM accounts ORDER BY name') == [
            (name, 'claude-bin', 'needs_login', 7, 0, 3, ACCOUNT_DATA)
            for name in ('primary-slot', 'secondary-slot')
        ] + [('usage-slot', 'chatgpt', 'needs_login', 1, 0, 1, '{}')]
        assert json.loads(rows('SELECT data FROM money_settings')[0][0]) == MOVED_MONEY
        assert rows('SELECT * FROM requests') == [(12, 'request', STARTED, 'reader', 'claude-code',
                                                   'GET', '/models', 'ok', REQUEST_DATA)]
        assert rows('SELECT * FROM money_history') == [('request', STARTED, 'reader', 'claude-code', HISTORY_DATA)]
        assert rows('SELECT slot,typeof(revision),length(revision) FROM money_rollup_dirty') == [
            (STARTED // 900_000, 'blob', 16)
        ]


FAILURES = ('group-collision', 'hint-conflict', 'wildcard-rule', 'invalid-allow', 'rate-collision',
            'rename-collision', 'grant-conflict')


def main(binary):
    with TemporaryDirectory(prefix='b8b-config-', dir='/tmp') as tmp:
        cli = IsolatedCLI(binary, Path(tmp))
        for name, version, reject in [(f'v{v}', v, None) for v in (8, 9, 11)] + [
            (case, 8, case) for case in FAILURES
        ]:
            root = Path(tmp) / name
            root.mkdir(mode=0o700)
            src, dst = root / 'original.db', root / 'migrated.db'
            seed(src, version, reject)
            original = snapshot(src)
            if reject:
                remaining = cli.deadline - time.monotonic()
                assert remaining > 0, 'fixture exceeded wall-clock budget'
                result = subprocess.run([cli.binary, 'db', 'migrate', 'proxy', src, dst], cwd=cli.cwd,
                                        env=cli.env, stdin=subprocess.DEVNULL, capture_output=True,
                                        text=True, timeout=min(8, remaining))
                assert result.returncode != 0 and not dst.exists(), f'{reject}: expected refusal'
                assert PLACEHOLDER not in result.stdout + result.stderr, f'{reject}: exposed placeholder'
                assert snapshot(src) == original, f'{reject}: input changed or temporary file leaked'
            else:
                cli.run('db', 'migrate', 'proxy', src, dst)
                cli.run('db', 'check', 'proxy', dst)
                assert snapshot(src)[:-1] == original[:-1], f'v{version}: input changed'
                assert set(root.iterdir()) == {src, dst}, f'v{version}: unexpected sidecar'
                assert_upgraded(dst, version)


if __name__ == '__main__':
    main(sys.argv[1])
