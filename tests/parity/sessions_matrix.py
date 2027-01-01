#!/usr/bin/env python3
"""Manual B8a differential test; supply synthetic fixtures only.

python3 -B tests/parity/sessions_matrix.py ABS_NATIVE CORPUS_DIR GO_UPGRADED_DIR

Both directories must contain offline sessions0 through sessions87. sessions0
is versionless; sessions87 exercises current-schema copy. The runner installs
only the native executable in a private temporary directory: neither the old
Go migration helper nor the pinned Go term-llm is installed or on PATH. No
oracle process runs. Use --version N (repeatable) to narrow a diagnostic run.
"""

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time


TARGET = 87
SIDECARS = ('-wal', '-shm', '-journal')
# Ignore DDL formatting/comments and optional IF NOT EXISTS; do not alter
# literal content, constraints, expressions, object names, or column order.
SQL_TOKEN = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]"
    r"|--[^\n]*|/\*[\s\S]*?\*/|[\w$]+|->>|->|>=|<=|<>|!=|==|\|\||[^\s]"
)
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
INDEX_PROBES = (
    ('session numbering', 'SELECT number, id FROM sessions INDEXED BY idx_sessions_number ORDER BY number'),
    ('message order', 'SELECT session_id, sequence, id, role FROM messages '
     'INDEXED BY idx_messages_session_sequence ORDER BY session_id, sequence'),
)


class Mismatch(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Mismatch(message)


def private_copy(source, target):
    shutil.copyfile(source, target)
    target.chmod(0o600)


def file_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def offline(path):
    return all(not os.path.lexists(f'{path}{suffix}') for suffix in SIDECARS)


def read_only(path):
    require(offline(path), f'{path.name} has a SQLite sidecar')
    return closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True))


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def sql_tokens(sql):
    if sql is None:
        return None
    tokens = []
    for token in SQL_TOKEN.findall(sql):
        if token.startswith(('--', '/*')):
            continue
        if token[0] in '"`[' and IDENTIFIER.fullmatch(token[1:-1]):
            token = token[1:-1]
        tokens.append(token if token.startswith(("'", '"', '`', '[')) else token.lower())
    # SQLite ordinarily strips IF NOT EXISTS itself. Match only the DDL prefix.
    prefix = 3 if tokens[1] in ('unique', 'virtual') else 2
    if tokens[prefix:prefix+3] == ['if', 'not', 'exists']:
        del tokens[prefix:prefix+3]
    if tokens[-1:] == [';']:
        tokens.pop()
    return tuple(tokens)


def schema(db):
    return {(kind, name, table): sql_tokens(sql) for kind, name, table, sql
            in db.execute('SELECT type, name, tbl_name, sql FROM main.sqlite_schema')}


def typed_rows(rows):
    # Distinguish SQLite's REAL and INTEGER storage classes even where Python
    # considers their values equal. Ignore only row order, not multiplicity.
    return Counter(tuple((type(value), value) for value in row) for row in rows)


def compare(actual, oracle):
    for name, db in (('native', actual), ('oracle', oracle)):
        require(db.execute('SELECT id, version FROM schema_version').fetchall() == [(1, TARGET)],
                f'{name}: not an unambiguous v{TARGET} store')
        require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], f'{name}: integrity check')
        require(db.execute('PRAGMA foreign_key_check').fetchone() is None, f'{name}: foreign key check')
        for marker in ('application_id', 'user_version'):
            require(db.execute(f'PRAGMA {marker}').fetchall() == [(0,)], f'{name}: nonzero {marker}')

    lhs, rhs = schema(actual), schema(oracle)
    differing = sorted(key[1] for key in lhs.keys() | rhs.keys() if lhs.get(key, ()) != rhs.get(key, ()))
    require(not differing, 'DDL differs: ' + ', '.join(differing))
    # Compare every application table and sqlite_sequence, not FTS shadow
    # rows: FTS segment layout depends on engine/transaction history.
    tables = oracle.execute("SELECT name FROM pragma_table_list WHERE schema='main' "
                            "AND type='table' AND name<>'sqlite_schema' ORDER BY name")
    differing = []
    for (table,) in tables:
        query = f'SELECT * FROM main.{ident(table)}'
        if typed_rows(actual.execute(query)) != typed_rows(oracle.execute(query)):
            differing.append(table)
    require(not differing, 'logical rows differ: ' + ', '.join(differing))

    for name, query in INDEX_PROBES:
        expected = oracle.execute(query).fetchall()
        require(expected, f'{name}: oracle has no indexed rows')
        require(actual.execute(query).fetchall() == expected, f'{name}: indexed query differs')

    # External-content messages_fts can return content rows even with a broken
    # inverted index. Compare every term's offsets and execute actual MATCH.
    for db in (actual, oracle):
        db.execute('CREATE VIRTUAL TABLE temp.b8a_vocab USING fts5vocab(main, messages_fts, instance)')
    vocab = 'SELECT term, doc, col, offset FROM temp.b8a_vocab ORDER BY term, doc, col, offset'
    expected = oracle.execute(vocab).fetchall()
    require(expected, 'oracle has no indexed terms')
    require(actual.execute(vocab).fetchall() == expected, 'FTS postings differ')
    match = 'SELECT rowid, text_content FROM main.messages_fts WHERE messages_fts MATCH ? ORDER BY rowid'
    for term in {row[0] for row in expected}:
        quoted = '"' + term.replace('"', '""') + '"'
        rhs = oracle.execute(match, (quoted,)).fetchall()
        require(rhs and actual.execute(match, (quoted,)).fetchall() == rhs, 'FTS MATCH differs')


def attempt(binary, work, env, source, upgraded, version):
    before = work / 'source.sqlite'
    after = work / 'upgraded.sqlite'
    require(offline(source), 'corpus snapshot has a SQLite sidecar')
    private_copy(source, before)
    checksum = file_digest(before)
    with read_only(before) as db:
        marker = db.execute("SELECT 1 FROM sqlite_schema WHERE name='schema_version'").fetchone()
        if version == 0:
            require(marker is None, 'sessions0 must be versionless')
        else:
            require(marker and db.execute('SELECT version FROM schema_version').fetchall() == [(version,)],
                    'corpus schema version does not match filename')

    def cli(*args):
        return subprocess.run([binary, 'db', *args], cwd=work, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=4)

    result = cli('migrate', 'sessions', before, after)
    require(file_digest(before) == checksum and offline(before), 'migration changed its source or left a sidecar')
    if result.returncode:
        require(not os.path.lexists(after) and offline(after), 'refusal published a destination or sidecar')
        require(not list(work.glob('.db22-*')), 'refusal left a staged copy')
        raise Mismatch(f'migration refused (status {result.returncode})')
    require(result.stdout.strip() == 'sessions schema v87 OK', 'unexpected migration success message')
    mode = after.lstat()
    require(stat.S_ISREG(mode.st_mode) and stat.S_IMODE(mode.st_mode) == 0o600 and
            mode.st_nlink == 1 and mode.st_uid == os.getuid() and offline(after),
            'destination is not a private offline regular file')
    require(not list(work.glob('.db22-*')), 'migration left a staged copy')
    checksum = file_digest(after)
    checked = cli('check', 'sessions', after)
    require(checked.returncode == 0 and checked.stdout.strip() == 'sessions schema v87 OK', 'db check failed')
    require(file_digest(after) == checksum and offline(after), 'db check changed destination or left a sidecar')
    with read_only(after) as actual, read_only(upgraded) as oracle:
        compare(actual, oracle)


def run(executable, corpus, go_upgraded, versions):
    for version in versions:
        for folder in (corpus, go_upgraded):
            require((folder / f'sessions{version}').is_file(), f'missing sessions{version} input')
    started = time.monotonic()
    failures = {}
    with tempfile.TemporaryDirectory(prefix='b8a-matrix-', dir='/tmp') as root:
        bindir = Path(root) / 'bin'
        bindir.mkdir(mode=0o700)
        binary = bindir / 'term-llm'
        shutil.copyfile(executable, binary)
        binary.chmod(0o700)
        for version in versions:
            with tempfile.TemporaryDirectory(prefix='case-', dir=root) as work:
                work = Path(work)
                home, temp = work / 'home', work / 'tmp'
                for d in (home, temp):
                    d.mkdir(mode=0o700)
                env = {'PATH': str(bindir), 'HOME': str(home), 'TMPDIR': str(temp),
                       'XDG_CONFIG_HOME': str(home / 'config'), 'XDG_DATA_HOME': str(home / 'data'),
                       'XDG_STATE_HOME': str(home / 'state'), 'XDG_CACHE_HOME': str(home / 'cache'),
                       'TERM_LLM_SKIP_UPDATE_CHECK': '1', 'LC_ALL': 'C', 'TZ': 'UTC'}
                name = f'sessions{version}'
                try:
                    attempt(binary, work, env, corpus / name, go_upgraded / name, version)
                except (Mismatch, OSError, sqlite3.Error) as error:
                    failures.setdefault(str(error), []).append(version)
                except subprocess.TimeoutExpired:
                    failures.setdefault('CLI timeout', []).append(version)
    for message, failed in failures.items():
        print(f'FAIL {len(failed)} start(s) [{", ".join(map(str, failed))}]: {message}')
    passed = len(versions) - sum(map(len, failures.values()))
    print(f'B8a native-only session parity: {passed}/{len(versions)} passed ({time.monotonic()-started:.1f}s)')
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('corpus', type=Path)
    parser.add_argument('go_upgraded', type=Path)
    parser.add_argument('--version', type=int, choices=range(TARGET+1), action='append', metavar='N')
    args = parser.parse_args()
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('binary must be an absolute path to the native executable')
    if not all(path.is_dir() for path in (args.corpus, args.go_upgraded)):
        parser.error('corpus and go_upgraded must be synthetic fixture directories')
    if args.corpus.samefile(args.go_upgraded):
        parser.error('corpus and go_upgraded must be different directories')
    try:
        return run(args.binary, args.corpus.resolve(), args.go_upgraded.resolve(),
                   sorted(set(args.version)) if args.version else range(TARGET+1))
    except (Mismatch, OSError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
