#!/usr/bin/env python3
"""Compare an isolated native CLI against offline, synthetic Go-upgraded copies.

python3 -B tests/parity/proxy_matrix.py ABS_NATIVE CORPUS_DIR GO_UPGRADED_DIR

The default checks proxy1..proxy17, sessions0..sessions87 and jobs0..jobs2.
Use --proxy-fixture NAME (repeatable) to run only named populated proxy pairs:
place a vintage SQLite snapshot and its independent v17 Go upgrade at NAME
in CORPUS_DIR and GO_UPGRADED_DIR respectively. No Go process, server or
network is used by this runner. Do not point it at operator databases.
"""

import argparse
from collections import Counter
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
import sessions_matrix as session_matrix

from sessions_matrix import Mismatch, file_digest, ident, offline, read_only, require, schema, typed_rows


TARGETS = {'proxy': 17, 'sessions': 87, 'jobs': 2}
CASES = [(kind, f'{kind}{v}', v) for kind, count in TARGETS.items()
         for v in range(int(kind == 'proxy'), count + 1)]
GENERATED_ID = re.compile(r'ns_[0-9a-f]{64}')


def file_snapshot(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and offline(path), 'fixture must be a regular offline file')
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, file_digest(path))


def table_exists(db, table):
    return db.execute("SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=?",
                      (table,)).fetchone() is not None


def check_final(db, kind, name):
    target = TARGETS[kind]
    require(db.execute('PRAGMA application_id').fetchall() == [(0,)], f'{name}: application_id')
    require(db.execute('PRAGMA user_version').fetchall() == [(target if kind == 'proxy' else 0,)],
            f'{name}: user_version')
    if kind == 'jobs':
        require(db.execute('SELECT id,version FROM main.jobs_v2_schema_version').fetchall() == [(1, target)],
                f'{name}: not an unambiguous jobs v{target} marker')
    require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], f'{name}: integrity check')
    require(db.execute('PRAGMA foreign_key_check').fetchone() is None, f'{name}: foreign key check')


def table_shape(db, table):
    # In addition to full normalized DDL (including CHECK constraints, partial
    # predicates and expression indexes), compare resolved columns and keys.
    # Retain FK ids and sequence so separate and composite FKs cannot collapse.
    return (db.execute('SELECT * FROM pragma_table_xinfo(?) ORDER BY cid', (table,)).fetchall(),
            db.execute('SELECT * FROM pragma_foreign_key_list(?) ORDER BY id,seq', (table,)).fetchall(),
            [(entry, db.execute('SELECT * FROM pragma_index_xinfo(?) ORDER BY seqno',
                                (entry[0],)).fetchall())
             for entry in db.execute('SELECT name,"unique",origin,partial FROM pragma_index_list(?) '
                                     'ORDER BY name', (table,))])


def document(value):
    require(isinstance(value, str), 'rewritten JSON is not stored as TEXT')

    def object_pairs(pairs):
        out = dict(pairs)
        require(len(out) == len(pairs), 'duplicate JSON object key in rewritten data')
        return out

    def invalid_constant(_):
        raise Mismatch('non-JSON value in rewritten data')

    try:
        return json.loads(value, object_pairs_hook=object_pairs, parse_int=Decimal,
                          parse_float=Decimal, parse_constant=invalid_constant)
    except (ValueError, ArithmeticError, RecursionError):
        raise Mismatch('invalid rewritten JSON') from None


def freeze(value):
    # Object serialization order/whitespace is immaterial, array order and
    # JSON types are substantive. Decimal preserves numeric precision; JSON
    # itself does not have separate INTEGER and REAL types like SQLite does.
    if isinstance(value, dict):
        return dict, tuple(sorted((k, freeze(v)) for k, v in value.items()))
    if isinstance(value, list):
        return list, tuple(map(freeze, value))
    return type(value), value


def native_ids(db):
    return Counter(row[0] for row in db.execute(
        "SELECT CASE WHEN json_valid(data) THEN json_extract(data,'$.claude_shared_id') END FROM main.accounts"))


def dirty_revisions(source, oracle, start):
    """Identify generated v12/v17 revisions without masking old tokens or slot IDs."""
    if start < 12:
        if start < 3:
            # v3 projects only positive-sequence requests into the new table.
            return {slot for (slot,) in source.execute(
                'SELECT DISTINCT started/900000 FROM main.requests WHERE seq>0')}, set()
        return {slot for (slot,) in source.execute('SELECT DISTINCT started/900000 FROM main.money_history')}, set()
    if start < 17:
        previous = dict(source.execute('SELECT slot,revision FROM main.money_rollup_dirty'))
        generated = {slot for (slot,) in oracle.execute('SELECT slot FROM main.money_rollup_dirty')} - previous.keys()
        # v17 uses a wall-clock cutoff. Use the pinned oracle's seeded slot
        # membership (not the runner clock), but only mask tokens for new
        # slots with corresponding source projection rows.
        eligible = {slot for (slot,) in source.execute('SELECT slot FROM main.money_rollup WHERE projection=1')}
        require(generated <= eligible, 'oracle seeded a revision without a source projection')
        return generated, set(previous.values())
    return set(), set()


def proxy_comparison(source, oracle, start):
    generated, occupied = set(), Counter()
    if start < 8 and table_exists(source, 'accounts'):
        # Precisely the v8 predicate; already-vaulted identities are never
        # normalized. v9 does not mutate account JSON.
        generated = {name for (name,) in source.execute("""
            SELECT name FROM main.accounts WHERE kind IN ('claude-code','agy-bin') AND
              (coalesce(json_extract(data,'$.credentials.mode'),'')!='shared_vault'
               OR coalesce(json_extract(data,'$.claude_shared_id'),'')='')
            """)}
        occupied = native_ids(source)

    rewritten = {'money_history'} if start < 3 else set()
    for table, next_version in (('configuration', 11), ('money_settings', 9)):
        if start < next_version and table_exists(source, table):
            query = f'SELECT data FROM main.{table} WHERE id=1'
            if source.execute(query).fetchall() != oracle.execute(query).fetchall():
                rewritten.add(table)
    return generated, occupied, rewritten, dirty_revisions(source, oracle, start)


def logical_rows(db, table, generated, occupied, rewritten, revisions):
    cursor = db.execute(f'SELECT * FROM main.{ident(table)}')
    if table == 'money_rollup_dirty' and revisions[0]:
        slots, used = revisions
        seen, minted, rows = set(), set(), []
        for slot, token in cursor:
            if slot in slots:
                require(isinstance(token, bytes) and len(token) == 16 and token not in used
                        and token not in minted, 'invalid or reused generated rollup revision')
                seen.add(slot)
                minted.add(token)
                token = '<generated-rollup-revision>'
            rows.append((slot, token))
        require(seen == slots, 'missing seeded rollup slots')
        return typed_rows(rows)
    if table not in rewritten and not (table == 'accounts' and generated):
        return typed_rows(cursor)
    fields = tuple(item[0] for item in cursor.description)
    data = fields.index('data')
    if table == 'money_history':
        # Only reached for fresh v3 projections, never pre-existing history.
        return typed_rows((*row[:data], freeze(document(row[data])), *row[data + 1:]) for row in cursor)
    rows = []
    seen = set()
    ids = native_ids(db) if table == 'accounts' else Counter()
    for row in cursor:
        row = list(row)
        if table == 'accounts':
            name = row[fields.index('name')]
            if name not in generated:
                rows.append(row)
                continue
            payload = document(row[data])
            require(isinstance(payload, dict), 'migrated account is not a JSON object')
            value = payload.get('claude_shared_id')
            require(isinstance(value, str) and GENERATED_ID.fullmatch(value) and
                    ids[value] == 1 and not occupied[value], 'invalid or reused generated v8 account identity')
            # Match that one nondeterministic field, not the surrounding
            # account data, state, generation, or credentials mode.
            payload['claude_shared_id'] = '<v8-generated-id>'
            seen.add(name)
        elif row[fields.index('id')] == 1:
            payload = document(row[data])
        else:
            rows.append(row)
            continue
        row[data] = freeze(payload)
        rows.append(row)
    require(table != 'accounts' or seen == generated, 'missing accounts selected by v8 migration')
    return typed_rows(rows)


def compare(actual, oracle, source, kind, start):
    if kind == 'sessions':
        # Reuse the session matrix's checked session markers, precise row/DDL comparison,
        # and FTS postings and MATCH checks (not physical FTS segments).
        session_matrix.compare(actual, oracle)
        return
    for name, db in (('native', actual), ('oracle', oracle)):
        check_final(db, kind, name)
    lhs, rhs = schema(actual), schema(oracle)
    names = sorted(key[1] for key in lhs.keys() | rhs.keys() if lhs.get(key, ()) != rhs.get(key, ()))
    require(not names, 'DDL differs: ' + ', '.join(names))
    options = proxy_comparison(source, oracle, start) if kind == 'proxy' else (set(), Counter(), set(), (set(), set()))
    # Includes sqlite_sequence: deleted high-water ids need not be visible in
    # application rows, but are observable by the next insertion.
    for table in sorted(name for kind, name, _ in rhs if kind == 'table'):
        require(table_shape(actual, table) == table_shape(oracle, table), f'SQLite schema differs: {table}')
        require(logical_rows(actual, table, *options) == logical_rows(oracle, table, *options),
                f'typed rows differ: {table}')


def check_start(db, kind, expected):
    if kind == 'proxy':
        start, = db.execute('PRAGMA user_version').fetchone()
        require(1 <= start <= TARGETS[kind], 'unexpected proxy input version')
    else:
        table = 'schema_version' if kind == 'sessions' else 'jobs_v2_schema_version'
        start = 0
        if table_exists(db, table):
            values = db.execute(f'SELECT version FROM main.{table}').fetchall()
            require(len(values) == 1 and type(values[0][0]) is int and values[0][0] > 0,
                    'unexpected input schema version')
            start = values[0][0]
    require(expected is None or start == expected, 'input version does not match the fixture name')
    return start


def attempt(binary, work, source, oracle, kind, expected):
    before, after = work / 'source.sqlite', work / 'upgraded.sqlite'
    originals = [file_snapshot(path) for path in (source, oracle)]
    session_matrix.private_copy(source, before)
    staged = file_snapshot(before)
    home, tmp = work / 'home', work / 'tmp'
    home.mkdir(mode=0o700)
    tmp.mkdir(mode=0o700)
    env = {'PATH': str(binary.parent), 'HOME': str(home), 'TMPDIR': str(tmp),
           'XDG_CONFIG_HOME': str(home / 'config'), 'XDG_DATA_HOME': str(home / 'data'),
           'XDG_STATE_HOME': str(home / 'state'), 'XDG_CACHE_HOME': str(home / 'cache'),
           'XDG_RUNTIME_DIR': str(home / 'runtime'), 'TERM_LLM_SKIP_UPDATE_CHECK': '1',
           'LC_ALL': 'C', 'TZ': 'UTC'}
    expected_message = f'{kind} schema v{TARGETS[kind]} OK'.encode()

    def cli(op, *paths):
        return subprocess.run([binary, 'db', op, kind, *paths], cwd=work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=4)

    try:
        with read_only(before) as db:
            start = check_start(db, kind, expected)
        result = cli('migrate', before, after)
        require(not list(work.glob('.dbcp-*')), 'migration leaked a private staging directory')
        if result.returncode:
            require(not os.path.lexists(after) and offline(after), 'refusal published a destination or sidecar')
            raise Mismatch(f'migration refused (status {result.returncode})')
        require(result.stdout.strip() == expected_message, 'unexpected migration success message')
        mode = after.lstat()
        require(stat.S_ISREG(mode.st_mode) and stat.S_IMODE(mode.st_mode) == 0o600 and
                mode.st_nlink == 1 and mode.st_uid == os.geteuid() and offline(after),
                'destination is not a private offline regular file')
        committed = file_snapshot(after)
        result = cli('check', after)
        require(result.returncode == 0 and result.stdout.strip() == expected_message, 'db check failed')
        require(cli('migrate', before, after).returncode != 0, 'existing destination accepted')
        require(file_snapshot(after) == committed, 'db check or refusal changed the destination')
        require(not list(work.glob('.dbcp-*')), 'existing-destination refusal leaked staging')
        with read_only(after) as actual, read_only(oracle) as go, read_only(before) as vintage:
            compare(actual, go, vintage, kind, start)
    finally:
        require(file_snapshot(before) == staged, 'migration changed its source or left a sidecar')
        require([file_snapshot(path) for path in (source, oracle)] == originals, 'fixture or oracle changed')


def run(executable, corpus, go_upgraded, cases):
    started = time.monotonic()
    failures = {}
    with tempfile.TemporaryDirectory(prefix='matrix-') as root:
        bindir = Path(root) / 'bin'
        bindir.mkdir(mode=0o700)
        binary = bindir / 'term-llm'
        shutil.copyfile(executable, binary)
        binary.chmod(0o700)
        for kind, name, expected in cases:
            with tempfile.TemporaryDirectory(prefix='case-', dir=root) as work:
                try:
                    attempt(binary, Path(work), corpus / name, go_upgraded / name, kind, expected)
                except Mismatch as error:
                    failures.setdefault(str(error), []).append(name)
                except subprocess.TimeoutExpired:
                    failures.setdefault('CLI timeout', []).append(name)
                except (OSError, sqlite3.Error) as error:
                    # No captured CLI output, SQL payloads, or private paths.
                    failures.setdefault(f'{type(error).__name__}: invalid or missing fixture/output', []).append(name)
    for message, names in failures.items():
        print(f'FAIL {len(names)} start(s) [{", ".join(names)}]: {message}')
    passed = len(cases) - sum(map(len, failures.values()))
    print(f'Native-only Go parity: {passed}/{len(cases)} passed ({time.monotonic() - started:.1f}s)')
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('corpus', type=Path)
    parser.add_argument('go_upgraded', type=Path)
    parser.add_argument('--proxy-fixture', action='append', metavar='NAME')
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('binary must be an absolute path to the native CLI')
    if not all(path.is_dir() for path in (args.corpus, args.go_upgraded)) or args.corpus.samefile(args.go_upgraded):
        parser.error('pass distinct synthetic corpus and Go oracle directories')
    cases = CASES
    if args.proxy_fixture:
        if any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) for name in args.proxy_fixture):
            parser.error('--proxy-fixture requires a simple file name, not a path')
        cases = [('proxy', name, None) for name in dict.fromkeys(args.proxy_fixture)]
    try:
        return run(args.binary, args.corpus.resolve(), args.go_upgraded.resolve(), cases)
    except OSError:
        parser.exit(1, 'could not start the isolated matrix runner\n')


if __name__ == '__main__':
    raise SystemExit(main())
