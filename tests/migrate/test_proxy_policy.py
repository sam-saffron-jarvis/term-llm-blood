"""Offline policy checks on stored v4 routes, including rule-level allows."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from session_schema_fixture import IsolatedCLI, snapshot
from proxy_schema_fixture import ROUTE, ROUTE_CONFIG, SCOPED_GRANTS, seed


def plans():
    # The historical grammar differs from the forwarding runtime. Preserve
    # custom methods and order; do not sort or approximate any allow list.
    route = dict(ROUTE_CONFIG, allow=['POST =/v1/items', 'GET /', 'M-SEARCH /a/.../'],
                 usage='off', redirects='refuse', enabled=False,
                 rules=[{'path_prefix': '/a/', 'allow': ['GET =/a/é']}])
    yield 'canonical', True, {'routes': [route]}
    for name, field in [
        ('method', {'allow': ['get /items']}),
        ('connect', {'allow': ['CONNECT /']}),
        ('encoded', {'allow': ['GET /a%2fb']}),
        ('duplicate', {'allow': ['GET /a', 'GET /a']}),
        ('wildcard', {'allow': ['GET /items/*']}),
        ('child', {'rules': [{'allow': ['GET =/a/../b']}]}),
        ('unclean', {'allow': ['GET /a//b']}),
        ('count', {'allow': [f'GET /{i}' for i in range(129)]}),
        ('account', {'account': 'not a slug'}),
        ('usage', {'usage': 'enabled'}),
        ('redirect', {'redirects': 'follow'}),
        ('model', {'model': 'unsupported'}),
        ('relay-only', {'client_values': []}),
        ('bool', {'enabled': 'false'}),
    ]:
        yield name, False, {'routes': [dict(route, **field)]}
    yield 'two-primary', False, {'routes': [dict(route, provider='pair'),
                                           {'name': 'second', 'provider': 'pair'}]}
    yield 'empty-guard-conflict', False, {
        'routes': [dict(route, provider='group')],
        'providers': {ROUTE: {'model': 'm'}, 'group': {'model': 'm', 'stall_guard': {}}},
    }
    yield 'bad-hint', False, {'routes': [route], 'providers': {ROUTE: {'reasoning': 'unknown'}}}
    yield 'hint-limit', False, {'routes': [route], 'providers': {ROUTE: {'allowed_models': ['a*']}}}


def prepare(src, document):
    seed(src, 4)
    with closing(sqlite3.connect(src)) as db, db:
        db.execute('UPDATE configuration SET data=? WHERE id=1', (json.dumps(document),))


def main(binary):
    with TemporaryDirectory(prefix='b8b-plan-', dir='/tmp') as tmp:
        cli = IsolatedCLI(binary, Path(tmp))
        for name, accepted, document in plans():
            src, dst = cli.cwd / f'{name}.sqlite', cli.cwd / f'{name}.out'
            prepare(src, document)
            before = snapshot(src)
            args = ['db', 'migrate', 'proxy', src, dst]
            if not accepted:
                run = subprocess.run([cli.binary, *args], cwd=cli.cwd, env=cli.env,
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=4)
                assert run.returncode == 1 and b'migration refused' in run.stderr, name
                assert not dst.exists() and before == snapshot(src), name
                continue
            cli.run(*args)
            cli.run('db', 'check', 'proxy', dst)
            assert before[:-1] == snapshot(src)[:-1]
            with closing(sqlite3.connect(dst.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
                result = json.loads(db.execute('SELECT data FROM configuration').fetchone()[0])
                assert result['routes'] == [dict(document['routes'][0], provider=ROUTE)]
                assert db.execute('SELECT caller,route,authority FROM grants ORDER BY caller').fetchall() == SCOPED_GRANTS
    print('OK: canonical policy and exact grants retained, incompatible plans refused')


if __name__ == '__main__':
    main(sys.argv[1])
