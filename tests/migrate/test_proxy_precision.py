"""Exact decimal comparisons for populated v9 config and v11 label rewrites.

Only an explicit --go-helper runs the pinned Go migration oracle, on its own disposable
copy. The standalone test compares against independently specified output.
"""

import argparse
from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

from session_schema_fixture import IsolatedCLI, isolated_root, snapshot
from test_proxy_config import seed, expected_config, MOVED_MONEY


PIN = 'b7125e815b99ed8a0722e1a58777730f439a92dfa778230ce4fd52f0c1ad8d47'
DECIMAL = '1.00000000000000001'
NESTED = ('{"nested":[-12.345678901234567890123456789,1.00000000000000002,'
          '{"value":8.999999999999999999e-145,"other":1e-500},null,false,'
          '9007199254740993,"1.00000000000000001"]}')


def exact(text):
    def unique(pairs):
        result = dict(pairs)
        assert len(result) == len(pairs), 'unexpected duplicate JSON key'
        return result
    return json.loads(text, parse_float=Decimal, parse_int=Decimal, object_pairs_hook=unique)


def extend(doc, version, money=False):
    # Substitute numeric JSON syntax, not float-rounded Python literals. These
    # extensions are opaque to the Go schema, including underneath edited items.
    doc = deepcopy(doc)
    doc['fixture_extension'] = 'DECIMAL_TOKEN'
    doc['quoted"key'] = 'NESTED_TOKEN'
    if money:
        doc['rates'][0]['opaque'] = 'NESTED_TOKEN'
    else:
        doc['routes'][0]['opaque'] = 'NESTED_TOKEN'
        doc['secrets']['fixture-key']['opaque'] = 'NESTED_TOKEN'
        if version == 8:
            doc['routes'][0]['rules'][0]['opaque'] = 'NESTED_TOKEN'
            doc['money']['rates'][0]['opaque'] = 'NESTED_TOKEN'
        else:
            doc['providers']['alias']['client']['opaque'] = 'NESTED_TOKEN'
    return json.dumps(doc).replace('"DECIMAL_TOKEN"', DECIMAL).replace('"NESTED_TOKEN"', NESTED)


def populate(source, version):
    seed(source, version)
    with closing(sqlite3.connect(source)) as db, db:
        for table in ('configuration', 'money_settings'):
            raw, = db.execute(f'SELECT data FROM {table} WHERE id=1').fetchone()
            data = extend(json.loads(raw), version, table == 'money_settings')
            db.execute(f'UPDATE {table} SET data=? WHERE id=1', (data,))


def verify(path, version):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (17,)
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        revision, raw = db.execute('SELECT revision,data FROM configuration WHERE id=1').fetchone()
        assert revision == 53
        doc = exact(raw)
        assert doc['fixture_extension'] == Decimal(DECIMAL), 'top-level decimal rounded'
        assert doc == exact(extend(expected_config(version), version)), 'nested config or identity drift'
        money = exact(db.execute('SELECT data FROM money_settings WHERE id=1').fetchone()[0])
        assert money == exact(extend(MOVED_MONEY, version, True)), 'money rate drift'
        return doc, money


def run(binary, oracle):
    if oracle:
        assert oracle.is_absolute() and hashlib.sha256(oracle.read_bytes()).hexdigest() == PIN
    with isolated_root() as tmp:
        root = Path(tmp)
        cli = IsolatedCLI(binary, root)
        for version in (8, 9):
            inputs = root / f'v{version}'
            inputs.mkdir(mode=0o700)
            source = inputs / 'source.db'
            populate(source, version)
            original = snapshot(source)
            expected = None
            if oracle:
                target = root / f'go-{version}.db'
                shutil.copy2(source, target)
                result = subprocess.run([oracle, 'proxy', target], cwd=cli.cwd, env=cli.env,
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
                assert result.returncode == 0, 'pinned Go oracle refused the synthetic input'
                expected = verify(target, version)
            dest = root / f'native-{version}.db'
            cli.run('db', 'migrate', 'proxy', source, dest)
            cli.run('db', 'check', 'proxy', dest)
            actual = verify(dest, version)
            if oracle:
                assert actual == expected, 'decimal-aware differential failed'
            assert snapshot(source) == original
            # A number outside the config decoder's range must not be rounded,
            # truncated or replaced by null in a published file.
            with closing(sqlite3.connect(source)) as db, db:
                db.execute("UPDATE configuration SET data=json_set(data,'$.huge',json('1e9999'))")
            before = snapshot(source)
            refused = inputs / 'unsupported.db'
            result = subprocess.run([cli.binary, 'db', 'migrate', 'proxy', source, refused],
                                    cwd=cli.cwd, env=cli.env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=8)
            assert result.returncode == 1 and b'migration refused' in result.stderr
            assert snapshot(source) == before and not refused.exists()
            print(f'PASS v{version} exact decimals and overflow refusal' +
                  (' (pinned Go compared on supported input)' if oracle else ' (CLI only)'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--go-helper', type=Path)
    args = parser.parse_args()
    run(args.binary, args.go_helper)
