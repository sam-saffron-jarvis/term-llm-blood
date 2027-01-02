#!/usr/bin/env python3
"""CLI tests for `sessions delete`, `name`, `tag`, `untag`, `reset`, `autotitle`, and `list --status/--tag`."""
from __future__ import annotations

import fcntl
import hashlib
import http.server
import json
import os
import pty
import select
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from session_inspect_fixture import create_v87


def make_env(root: Path) -> dict[str, str]:
    tmp = root / 'tmp'
    tmp.mkdir(parents=True, exist_ok=True)
    return {
        'PATH': '/usr/bin:/bin',
        'HOME': str(root),
        'XDG_CONFIG_HOME': str(root / 'cfg'),
        'XDG_DATA_HOME': str(root / 'data'),
        'XDG_STATE_HOME': str(root / 'state'),
        'TMPDIR': str(tmp),
        'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        'TERM': 'dumb',
        'LC_ALL': 'C.UTF-8',
    }


def go_scratch_dir(root: Path, db: Path, session_id: str) -> Path:
    tmp_base = (root / 'tmp').resolve()
    user_root = tmp_base / f'term-llm-{os.getuid()}'
    store_id = str(db.parent.resolve() / db.name)
    h = hashlib.sha256(b'term-llm-scratch-v1\x00' + store_id.encode('utf-8') + b'\x00' + session_id.encode('utf-8')).hexdigest()[:32]
    return user_root / h


def make_sessions_db(path: Path) -> None:
    create_v87(path)
    conn = sqlite3.connect(str(path))
    rows = [
        ('20260601-100000-0000000000000001', 1, 'AlphaSession', 'alpha summary', 'complete', '', '2026-06-01T10:00:00Z'),
        ('20260601-110000-0000000000000002', 2, 'BetaError', 'beta summary', 'error', 'devops', '2026-06-01T11:00:00Z'),
        ('20260601-120000-0000000000000003', 3, '', 'gamma summary', 'interrupted', '', '2026-06-01T12:00:00Z'),
    ]
    for sid, num, name, summ, status, tags, ts in rows:
        conn.execute(
            """INSERT INTO sessions(id, number, name, summary, provider, provider_key, model, mode,
                                    status, tags, created_at, updated_at, user_turns, llm_turns)
               VALUES(?, ?, ?, ?, 'fixture', 'fixture', 'fixture-model', 'chat', ?, ?, ?, ?, 1, 1)""",
            (sid, num, name, summ, status, tags, ts, ts),
        )
        conn.execute(
            """INSERT INTO messages(session_id, role, parts, text_content, created_at, sequence)
               VALUES(?, 'user', ?, ?, ?, 0)""",
            (sid, json.dumps([{'Type': 'text', 'Text': f'Working on OAuth middleware refactor for session {num}.'}]),
             f'Working on OAuth middleware refactor for session {num}.', ts),
        )
        conn.execute(
            """INSERT INTO messages(session_id, role, parts, text_content, created_at, sequence)
               VALUES(?, 'assistant', ?, ?, ?, 1)""",
            (sid, json.dumps([{'Type': 'text', 'Text': f'Refactored OAuth token refresh and retry backoff for session {num}.'}]),
             f'Refactored OAuth token refresh and retry backoff for session {num}.', ts),
        )
    conn.commit()
    conn.close()


def run_cli(binary: str, root: Path, *args: str, ok: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        [binary, *args],
        env=make_env(root),
        cwd=root,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert (p.returncode == 0) == ok, (args, p.returncode, p.stdout, p.stderr)
    return p


class FakeFastServer:
    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests = []
        self.server = None
        self.thread = None
        self.base_url = ''

    def __enter__(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                idx = len(parent.requests)
                parent.requests.append(body)
                content = parent.handler_fn(idx, body)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                for chunk in (
                    {
                        'id': f'chatcmpl-{idx}',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': content}, 'finish_reason': None}],
                    },
                    {
                        'id': f'chatcmpl-{idx}',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                    },
                ):
                    self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode('utf-8'))
                self.wfile.write(b'data: [DONE]\n\n')
                self.wfile.flush()

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        port = self.server.server_address[1]
        self.base_url = f'http://127.0.0.1:{port}/v1'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def run_pty(binary: str, root: Path, args: list[str], send_text: str, term: str = 'xterm-256color') -> tuple[int, str]:
    master, slave = pty.openpty()
    env = make_env(root)
    env['TERM'] = term
    proc = subprocess.Popen(
        [binary, *args],
        env=env,
        cwd=root,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
    )
    os.close(slave)
    out = bytearray()
    sent = False
    deadline = time.time() + 15
    try:
        while time.time() < deadline:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out.extend(chunk)
                if not sent and b"Type 'yes' to confirm:" in out:
                    os.write(master, send_text.encode('utf-8'))
                    sent = True
            elif proc.poll() is not None:
                break
    finally:
        os.close(master)
        proc.wait(timeout=5)
    return proc.returncode, out.decode('utf-8', errors='replace')


def test_name_tag_untag_list_delete_and_reset(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('{}\n', encoding='utf-8')
        db = root / 'sessions.db'
        make_sessions_db(db)

        # 1. `sessions name`
        p = run_cli(binary, root, 'sessions', 'name', '--session-db', str(db), '1', 'Auth refactor')
        assert 'Session #1 named: Auth refactor' in p.stdout, p.stdout
        conn = sqlite3.connect(str(db))
        row = conn.execute('SELECT name, title_source FROM sessions WHERE number = 1').fetchone()
        conn.close()
        assert row == ('Auth refactor', 'user'), row

        # Short ID prefix selector works too (Go YYMMDD-HHMM format)
        p = run_cli(binary, root, 'sessions', 'name', '--session-db', str(db), '260601-1200', 'Gamma Work')
        assert 'Session #3 named: Gamma Work' in p.stdout, p.stdout
        run_cli(binary, root, 'sessions', 'name', '--session-db', str(db), '999', 'Nope', ok=False)

        # 2. `sessions tag` and `sessions untag`
        p = run_cli(binary, root, 'sessions', 'tag', '--session-db', str(db), '#1', 'Bug', 'FEATURE', ' ops ')
        assert 'Added tags to session #1: bug, feature, ops' in p.stdout, p.stdout
        p_dup = run_cli(binary, root, 'sessions', 'tag', '--session-db', str(db), '1', 'BUG', '  ')
        assert 'No new tags to add' in p_dup.stdout, p_dup.stdout

        p_un = run_cli(binary, root, 'sessions', 'untag', '--session-db', str(db), '1', 'FEATURE', 'missing')
        assert 'Removed tags from session #1: feature' in p_un.stdout, p_un.stdout
        p_un2 = run_cli(binary, root, 'sessions', 'untag', '--session-db', str(db), '1', 'missing')
        assert 'No tags to remove' in p_un2.stdout, p_un2.stdout

        conn = sqlite3.connect(str(db))
        tags = conn.execute('SELECT tags FROM sessions WHERE number = 1').fetchone()[0]
        conn.close()
        assert tags == 'bug,ops', tags

        # 3. `sessions list --status` and `--tag` (including --limit 0 = unlimited like Go)
        p_err = run_cli(binary, root, 'sessions', 'list', '--session-db', str(db), '--limit', '0', '--status', 'error')
        assert 'BetaError' in p_err.stdout and 'Auth refactor' not in p_err.stdout, p_err.stdout

        p_tag = run_cli(binary, root, 'sessions', 'list', '--session-db', str(db), '--tag', 'ops')
        assert 'Auth refactor' in p_tag.stdout and 'BetaError' not in p_tag.stdout, p_tag.stdout

        # Invalid status fails
        run_cli(binary, root, 'sessions', 'list', '--session-db', str(db), '--status', 'bogus', ok=False)

        # 4. `sessions delete` cascades messages, deletes session scratch dir & agy state,
        #    and NEVER follows symlinks or touches other sessions' scratch/agy data.
        sid1 = '20260601-100000-0000000000000001'
        sid2 = '20260601-110000-0000000000000002'
        sid3 = '20260601-120000-0000000000000003'
        scratch1 = go_scratch_dir(root, db, sid1)
        scratch2 = go_scratch_dir(root, db, sid2)
        scratch3 = go_scratch_dir(root, db, sid3)
        user_root = scratch1.parent
        user_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(user_root, 0o700)

        # Session #1 scratch (must survive deleting #2 and #3)
        scratch1.mkdir(mode=0o700)
        os.chmod(scratch1, 0o700)
        (scratch1 / 'keep.txt').write_text('keep-1', encoding='utf-8')

        # Session #2 scratch with nested auto/ spill file + internal symlink to external file
        outside_file = root / 'outside_preserved.txt'
        outside_file.write_text('must-not-delete', encoding='utf-8')
        scratch2.mkdir(mode=0o700)
        os.chmod(scratch2, 0o700)
        (scratch2 / 'auto').mkdir(mode=0o700)
        (scratch2 / 'auto' / 'spill-1.txt').write_text('tool-output', encoding='utf-8')
        os.symlink(outside_file, scratch2 / 'link-out')

        # Session #3 scratch replaced with a symlink to an external directory (must NOT follow!)
        outside_dir = root / 'outside_target_dir'
        outside_dir.mkdir(mode=0o700)
        (outside_dir / 'secret.txt').write_text('survive', encoding='utf-8')
        os.symlink(outside_dir, scratch3)

        # Native agy-safe state dirs for #1 and #2
        agy_sessions = root / 'state' / 'term-llm' / 'agy-safe' / 'sessions'
        agy_p1 = agy_sessions / 'profile-1'
        agy_p2 = agy_sessions / 'profile-2'
        agy_p1.mkdir(parents=True, mode=0o700)
        agy_p2.mkdir(parents=True, mode=0o700)
        (agy_p1 / 'term-llm-state.json').write_text(json.dumps({'owner': sid1, 'sessionID': 'native-1'}), encoding='utf-8')
        (agy_p2 / 'term-llm-state.json').write_text(json.dumps({'owner': sid2, 'sessionID': 'native-2'}), encoding='utf-8')

        p_del = run_cli(binary, root, 'sessions', 'delete', '--session-db', str(db), '#2')
        assert 'Deleted session: #2' in p_del.stdout, p_del.stdout
        conn = sqlite3.connect(str(db))
        cnt_s = conn.execute('SELECT COUNT(*) FROM sessions WHERE number = 2').fetchone()[0]
        cnt_m = conn.execute("SELECT COUNT(*) FROM messages WHERE session_id = ?", (sid2,)).fetchone()[0]
        conn.close()
        assert cnt_s == 0 and cnt_m == 0, (cnt_s, cnt_m)
        assert not os.path.lexists(scratch2), 'session #2 scratch dir must be deleted'
        assert outside_file.read_text(encoding='utf-8') == 'must-not-delete', 'symlink target inside scratch must survive'
        assert (scratch1 / 'keep.txt').read_text(encoding='utf-8') == 'keep-1', 'other session scratch must survive'
        assert not os.path.lexists(agy_p2), 'owned agy-safe session dir must be deleted'
        assert (agy_p1 / 'term-llm-state.json').exists(), 'other session agy-safe dir must survive'

        # Deleting #3 where scratch path is a symlink must NOT delete outside_dir or its contents!
        p_del3 = run_cli(binary, root, 'sessions', 'delete', '--session-db', str(db), '#3')
        assert 'Deleted session: #3' in p_del3.stdout, p_del3.stdout
        assert (outside_dir / 'secret.txt').read_text(encoding='utf-8') == 'survive', 'symlinked scratch target must not be deleted'
        assert os.path.islink(scratch3), 'symlink at scratch path must be refused, not followed'

        run_cli(binary, root, 'sessions', 'delete', '--session-db', str(db), '#2', ok=False)

        # 5. `sessions reset`: non-interactive denied -> DB preserved!
        p_deny = run_cli(binary, root, 'sessions', 'reset', '--session-db', str(db), ok=False)
        assert '--yes' in p_deny.stderr, p_deny.stderr
        assert db.exists(), 'DB must not be deleted when non-interactive reset is denied'

        # Interactive abort ('no') -> DB preserved!
        rc_no, out_no = run_pty(binary, root, ['sessions', 'reset', '--session-db', str(db)], 'no\n')
        assert rc_no == 0 and 'Aborted.' in out_no, (rc_no, out_no)
        assert db.exists(), 'DB must not be deleted when user aborts interactive reset'

        # Interactive confirm ('yes') -> DB + WAL + SHM deleted!
        wal = Path(str(db) + '-wal')
        shm = Path(str(db) + '-shm')
        wal.write_bytes(b'wal')
        shm.write_bytes(b'shm')
        rc_yes, out_yes = run_pty(binary, root, ['sessions', 'reset', '--session-db', str(db)], 'yes\n')
        assert rc_yes == 0 and 'Sessions database deleted.' in out_yes, (rc_yes, out_yes)
        assert not db.exists() and not wal.exists() and not shm.exists()

        # Reset when DB missing -> graceful message
        p_missing = run_cli(binary, root, 'sessions', 'reset', '--yes', '--session-db', str(db))
        assert 'No sessions database found.' in p_missing.stdout, p_missing.stdout

        # Re-create and reset with --yes non-interactively
        make_sessions_db(db)
        p_yes = run_cli(binary, root, 'sessions', 'reset', '--yes', '--session-db', str(db))
        assert 'Sessions database deleted.' in p_yes.stdout, p_yes.stdout
        assert not db.exists()


def test_autotitle(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = root / 'sessions.db'
        make_sessions_db(db)

        # Make session #2 very recent so --min-age skips it.
        now_iso = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        conn = sqlite3.connect(str(db))
        conn.execute('UPDATE sessions SET updated_at = ? WHERE number = 2', (now_iso,))
        conn.commit()
        conn.close()

        def handler(idx, body):
            # Return rejected trivial title for session #3, good title for session #1.
            user_text = body['messages'][-1]['content']
            if 'session 3' in user_text:
                return json.dumps({'short_title': None, 'long_title': None, 'confidence': 0.0})
            return json.dumps({
                'short_title': 'OAuth Middleware Refactor!',
                'long_title': 'Refactor OAuth middleware token refresh and retry backoff logic.',
                'confidence': 0.91,
            })

        with FakeFastServer(handler) as srv:
            cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(
                f'default_provider: fixture\n'
                f'providers:\n'
                f'  fixture:\n'
                f'    type: openai_compatible\n'
                f'    base_url: {srv.base_url}\n'
                f'    api_key: dummy-key\n'
                f'    model: fixture-model\n'
                f'    fast_model: fast-fixture-model\n',
                encoding='utf-8',
            )

            # 1. Dry run previews without saving
            p_dry = run_cli(binary, root, 'sessions', 'autotitle', '--session-db', str(db), '--dry-run', '--verbose')
            assert 'OAuth Middleware Refactor' in p_dry.stdout, p_dry.stdout
            assert '(dry run)' in p_dry.stdout, p_dry.stdout
            assert 'recent (< 3m0s): 1' in p_dry.stdout, p_dry.stdout
            assert 'rejected' in p_dry.stderr, p_dry.stderr
            conn = sqlite3.connect(str(db))
            s1_gen = conn.execute('SELECT generated_short_title FROM sessions WHERE number = 1').fetchone()[0]
            s3_skip = conn.execute('SELECT title_skipped_at FROM sessions WHERE number = 3').fetchone()[0]
            conn.close()
            assert not s1_gen and not s3_skip, (s1_gen, s3_skip)

            # 2. Real run saves title for #1 (preserving custom Name!) and marks #3 as skipped
            p_real = run_cli(binary, root, 'sessions', 'autotitle', '--session-db', str(db))
            assert 'save:    ok' in p_real.stdout, p_real.stdout
            assert 'Saved titles for 1 sessions.' in p_real.stdout, p_real.stdout
            conn = sqlite3.connect(str(db))
            s1 = conn.execute(
                'SELECT name, generated_short_title, generated_long_title, title_source, title_basis_msg_seq FROM sessions WHERE number = 1'
            ).fetchone()
            s3_skip = conn.execute('SELECT title_skipped_at FROM sessions WHERE number = 3').fetchone()[0]
            conn.close()
            assert s1[0] == 'AlphaSession', s1
            assert s1[1] == 'OAuth Middleware Refactor', s1
            assert s1[2] == 'Refactor OAuth middleware token refresh and retry backoff logic', s1
            assert s1[3] == 'user', s1
            assert s1[4] == 1, s1
            assert s3_skip, 'rejected session #3 must be marked title_skipped_at'

            # 3. Second run skips all 3 without calling provider!
            before = len(srv.requests)
            p_again = run_cli(binary, root, 'sessions', 'autotitle', '--session-db', str(db))
            assert len(srv.requests) == before, 'second autotitle must not call provider'
            assert 'No sessions need titles.' in p_again.stdout, p_again.stdout
            assert 'trivial (skipped until updated): 1' in p_again.stdout, p_again.stdout

            # 4. --force --min-age 0s regenerates even recent + titled + trivial sessions!
            p_force = run_cli(binary, root, 'sessions', 'autotitle', '--session-db', str(db), '--force', '--min-age', '0s')
            assert 'Saved titles for 2 sessions.' in p_force.stdout, p_force.stdout


def test_delete_agy_lock_and_clean(binary: str):
    """Verify `sessions delete` invokes `agy conversations clean -y <id>` with agy-safe/home HOME
    when unlocked, and preserves the profile + warns when owner.lock or native lock is held."""
    sid = '20260601-110000-0000000000000002'

    # Case 1: Profile free -> invokes `agy conversations clean -y native-2` with HOME=.../agy-safe/home, then removes profile.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = root / 'sessions.db'
        make_sessions_db(db)
        fake_bin = root / 'bin'
        fake_bin.mkdir()
        agy_log = root / 'agy.log'
        fake_agy = fake_bin / 'agy'
        fake_agy.write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$HOME" "$*" >> "{agy_log}"\n', encoding='utf-8')
        fake_agy.chmod(0o755)
        env = make_env(root)
        env['PATH'] = f'{fake_bin}:/usr/bin:/bin'

        agy_root = root / 'state' / 'term-llm' / 'agy-safe'
        prof = agy_root / 'sessions' / 'prof2'
        prof.mkdir(parents=True, mode=0o700)
        (prof / 'term-llm-state.json').write_text(json.dumps({'owner': sid, 'sessionID': 'native-2'}), encoding='utf-8')
        (prof / 'owner.lock').write_text('', encoding='utf-8')

        p = subprocess.run([binary, 'sessions', 'delete', '--session-db', str(db), '#2'],
                           env=env, cwd=root, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
        assert p.returncode == 0 and 'Deleted session: #2' in p.stdout, (p.returncode, p.stdout, p.stderr)
        assert not prof.exists(), 'unlocked agy profile must be removed'
        assert agy_log.exists(), 'fake agy must have been invoked'
        logged = agy_log.read_text(encoding='utf-8').strip()
        expected_home = str(agy_root / 'home')
        assert logged == f'{expected_home}|conversations clean -y native-2', logged

    # Case 2: owner.lock held by another process -> keeps profile, skips agy, warns, still deletes session row.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = root / 'sessions.db'
        make_sessions_db(db)
        fake_bin = root / 'bin'
        fake_bin.mkdir()
        agy_log = root / 'agy.log'
        fake_agy = fake_bin / 'agy'
        fake_agy.write_text(f'#!/bin/sh\necho "$@" >> "{agy_log}"\n', encoding='utf-8')
        fake_agy.chmod(0o755)
        env = make_env(root)
        env['PATH'] = f'{fake_bin}:/usr/bin:/bin'

        agy_root = root / 'state' / 'term-llm' / 'agy-safe'
        prof = agy_root / 'sessions' / 'prof2'
        prof.mkdir(parents=True, mode=0o700)
        (prof / 'term-llm-state.json').write_text(json.dumps({'owner': sid, 'sessionID': 'native-2'}), encoding='utf-8')
        with open(prof / 'owner.lock', 'w') as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            p = subprocess.run([binary, 'sessions', 'delete', '--session-db', str(db), '#2'],
                               env=env, cwd=root, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
        assert p.returncode == 0 and 'Deleted session: #2' in p.stdout, (p.returncode, p.stdout, p.stderr)
        assert prof.exists() and (prof / 'term-llm-state.json').exists(), 'locked agy profile MUST NOT be removed'
        assert not agy_log.exists(), 'agy must NOT be invoked while owner.lock is held'
        assert p.stderr.strip(), 'warning expected on stderr when owner.lock is held'

    # Case 3: locks/<native-id>.lock held -> keeps profile, skips agy, warns, still deletes session row.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        db = root / 'sessions.db'
        make_sessions_db(db)
        fake_bin = root / 'bin'
        fake_bin.mkdir()
        agy_log = root / 'agy.log'
        fake_agy = fake_bin / 'agy'
        fake_agy.write_text(f'#!/bin/sh\necho "$@" >> "{agy_log}"\n', encoding='utf-8')
        fake_agy.chmod(0o755)
        env = make_env(root)
        env['PATH'] = f'{fake_bin}:/usr/bin:/bin'

        agy_root = root / 'state' / 'term-llm' / 'agy-safe'
        prof = agy_root / 'sessions' / 'prof2'
        locks = agy_root / 'locks'
        prof.mkdir(parents=True, mode=0o700)
        locks.mkdir(parents=True, mode=0o700)
        (prof / 'term-llm-state.json').write_text(json.dumps({'owner': sid, 'sessionID': 'native-2'}), encoding='utf-8')
        with open(locks / 'native-2.lock', 'w') as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            p = subprocess.run([binary, 'sessions', 'delete', '--session-db', str(db), '#2'],
                               env=env, cwd=root, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)
        assert p.returncode == 0 and 'Deleted session: #2' in p.stdout, (p.returncode, p.stdout, p.stderr)
        assert prof.exists(), 'profile with held native conversation lock MUST NOT be removed'
        assert not agy_log.exists(), 'agy must NOT be invoked while native lock is held'
        assert p.stderr.strip(), 'warning expected on stderr when native lock is held'


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_name_tag_untag_list_delete_and_reset(binary)
    test_delete_agy_lock_and_clean(binary)
    test_autotitle(binary)
    print('OK: sessions delete, name, tag, untag, reset, autotitle, and list --status/--tag')
