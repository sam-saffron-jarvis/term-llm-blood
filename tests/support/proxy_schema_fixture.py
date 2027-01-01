"""Portable synthetic schemas for the early proxy upgrade journey (no Go at runtime)."""

from contextlib import closing
import json
import sqlite3


# Frozen proxy v1 DDL transcribed from the pinned Go 721c9686 synthetic vintage.
# v2 only renames grants.origin and drops old grants. v4 adds the account,
# timeline and pairing DDL below from money_store.go and migration.go.
V1_SCHEMA = """
CREATE TABLE configuration (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE secrets (name TEXT PRIMARY KEY, origin TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE callers (id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL,
                      created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE grants (caller TEXT NOT NULL, route TEXT NOT NULL, origin TEXT NOT NULL, PRIMARY KEY(caller,route));
CREATE TABLE requests (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, started INTEGER NOT NULL,
                      caller TEXT NOT NULL, route TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL,
                      outcome TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX requests_time ON requests(started,seq);
CREATE INDEX requests_caller ON requests(caller,seq);
CREATE INDEX requests_route ON requests(route,seq);
"""

V4_EXTRA_SCHEMA = """
CREATE TABLE accounts (name TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
                       generation INTEGER NOT NULL, expires INTEGER NOT NULL, updated INTEGER NOT NULL,
                       data TEXT NOT NULL);
CREATE TABLE money_settings(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);
CREATE TABLE money_history(request_id TEXT PRIMARY KEY,started INTEGER NOT NULL,caller TEXT NOT NULL,
                           route TEXT NOT NULL,data TEXT NOT NULL);
CREATE INDEX money_history_started ON money_history(started,request_id);
CREATE TABLE connect_requests (
 id TEXT PRIMARY KEY, secret_hash TEXT NOT NULL, peer TEXT NOT NULL,
 status TEXT NOT NULL, expires INTEGER NOT NULL, retained_until INTEGER NOT NULL,
 result_expires INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
);
CREATE INDEX connect_requests_peer ON connect_requests(peer,status,expires);
CREATE TABLE connect_managed (
 account TEXT PRIMARY KEY, route TEXT UNIQUE NOT NULL, prefix TEXT UNIQUE NOT NULL,
 authority TEXT NOT NULL, spec TEXT NOT NULL, request_id TEXT NOT NULL
);
"""

ROUTE = 'orchard'
ORIGIN = 'https://orchard.invalid:443'
ROUTE_CONFIG = {'name': ROUTE, 'upstream': ORIGIN + '/v1', 'local_prefix': '/orchard/',
                'allow': ['POST =/responses']}
CONFIG_REVISION = 31
# All custody, grant and caller fields are opaque inert markers, not usable credentials.
CALLERS = [('gardener', 'Orchard volunteer', 'fixture-hash-active', 41, 0),
           ('retired', 'Retired volunteer', 'fixture-hash-revoked', 42, 1)]
SCOPED_GRANTS = [('gardener', ROUTE, 'fixture-exact-authority-active'),
                 ('retired', ROUTE, 'fixture-exact-authority-revoked')]
PAYG = {'billing': 'pay_as_you_go', 'kind': 'unmeasured', 'reason': 'Synthetic unavailable usage.'}
USAGE = {'protocol': 'responses', 'usage': {
    'input': 9, 'cached_input': 0, 'cache_write': -1, 'output': 3, 'reasoning': 0,
    'total': 12, 'model': 'orchard-small', 'tier': '', 'ambiguous': False,
    'source': 'reported', 'turns': 1,
}}
SETTINGS = {"timezone": "UTC", "budget": {"currency": "USD", "limit_micros": 4200}}
FROZEN_MONEY = {'Started': '1970-01-01T00:45:00Z', 'DeviceID': 'gardener',
                'Device': 'Orchard volunteer', 'App': '', 'Provider': 'Fossilized orchard label',
                'Paused': False, 'Money': {'billing': 'local', 'kind': 'none'}}


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def requests(version):
    # Intentionally inconsistent payload identity verifies that v3 backfills
    # relational columns, and malformed JSON stays in request history verbatim.
    rows = [
        (4, 'default', 900_123, 'retired', ROUTE, 'GET', 'models', 'complete',
         dump({'id': 'payload-id', 'caller_id': 'payload-caller', 'started': 10,
               'route': 'payload-route', 'caller_name': 'Verger 雪', 'local_prefix': '/orchard/'})),
        (7, 'malformed', 1_800_000, 'gardener', ROUTE, 'PATCH', '/broken', 'failed', '{invalid'),
        (15, 'meter', 2_700_000, 'gardener', ROUTE, 'POST', '/responses', 'complete',
         dump({'method': 'POST', 'status': 201, 'path': '/responses', 'outcome': 'complete',
               'provider': 'Historical orchard label', 'provider_id': 'historical-orchard',
               'caller_name': 'Orchard volunteer', 'tag': 'test', 'app': 'orchard-client',
               'revision': 12, 'money': PAYG, 'usage': USAGE})),
        (16, 'token-count', 2_700_001, 'gardener', ROUTE, 'POST', '/responses/input_tokens', 'complete',
         dump({'method': 'POST', 'status': 200, 'path': '/responses/input_tokens/',
               'outcome': 'complete', 'money': PAYG, 'revision': 13})),
    ]
    if version == 4:
        return rows[2:3]
    # Go reads v3 backfill in pages of 128; exercise sparse IDs across the boundary.
    return rows + [(30 + 2 * i, f'page-{i:03}', 3_600_000 + i, 'gardener', ROUTE,
                    'GET', '/history', 'complete', '{}') for i in range(129)]


def seed(path, version):
    """Create one private early-version fixture with deterministic, fictional rows."""
    assert version in (1, 2, 4)
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(V1_SCHEMA)
        if version >= 2:
            db.execute('ALTER TABLE grants RENAME COLUMN origin TO authority')
        if version == 4:
            db.executescript(V4_EXTRA_SCHEMA)
            db.execute('INSERT INTO money_settings VALUES (1,?)', (dump(SETTINGS),))
            db.execute('INSERT INTO money_history VALUES (?,?,?,?,?)',
                       ('meter', 2_700_000, 'gardener', ROUTE, dump(FROZEN_MONEY)))
            db.execute('INSERT INTO connect_requests VALUES (?,?,?,?,?,?,?,?)',
                       ('pair-fixture', 'fixture-pair-marker', 'fixture-peer', 'approved', 10, 12, 11, '{}'))
            db.execute('INSERT INTO connect_managed VALUES (?,?,?,?,?,?)',
                       ('pair-account', 'pair-route', '/pair/', 'fixture-pair-scope', '{}', 'pair-fixture'))
        db.execute(f'PRAGMA user_version={version}')
        db.execute('INSERT INTO configuration VALUES (1,?,?)',
                   (CONFIG_REVISION, dump({'routes': [ROUTE_CONFIG]})))
        db.executemany('INSERT INTO callers VALUES (?,?,?,?,?)', CALLERS)
        grants = [(caller, route, ORIGIN) for caller, route, _ in SCOPED_GRANTS] if version == 1 else SCOPED_GRANTS
        db.executemany('INSERT INTO grants VALUES (?,?,?)', grants)
        db.executemany('INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?)', requests(version))
        db.commit()
