#!/usr/bin/env python3
"""Run with python3 -B tests/memory/test_memory_mine.py ./term-llm."""

import datetime as dt
import http.server
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def make_sessions_db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE schema_version (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES(1, 87);
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            number INTEGER,
            name TEXT,
            summary TEXT,
            provider TEXT NOT NULL DEFAULT 'ollama',
            provider_key TEXT DEFAULT 'ollama',
            model TEXT NOT NULL DEFAULT 'fixture',
            mode TEXT DEFAULT 'chat',
            agent TEXT DEFAULT '',
            cwd TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            archived BOOLEAN DEFAULT 0,
            pinned BOOLEAN DEFAULT 0,
            parent_id TEXT,
            is_subagent BOOLEAN DEFAULT 0,
            search BOOLEAN DEFAULT 0,
            tools TEXT DEFAULT '',
            mcp TEXT DEFAULT '',
            user_turns INTEGER DEFAULT 0,
            llm_turns INTEGER DEFAULT 0,
            tool_calls INTEGER DEFAULT 0,
            input_tokens INTEGER DEFAULT 0,
            cached_input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            last_total_tokens INTEGER DEFAULT 0,
            last_message_count INTEGER DEFAULT 0,
            message_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'complete',
            tags TEXT DEFAULT ''
        );
        CREATE INDEX idx_sessions_number ON sessions(number DESC);
        CREATE INDEX idx_sessions_updated_at ON sessions(updated_at DESC);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            parts TEXT NOT NULL DEFAULT '[]',
            text_content TEXT,
            duration_ms INTEGER DEFAULT 0,
            turn_index INTEGER DEFAULT 0,
            created_at TIMESTAMP NOT NULL,
            sequence INTEGER NOT NULL,
            compaction_tail BOOLEAN DEFAULT 0
        );
        CREATE INDEX idx_messages_session_id ON messages(session_id, sequence);
    """)
    conn.commit()
    return conn


def add_session(conn, sid, number, agent='alpha', status='complete', updated_at='2026-06-01T12:00:00Z',
                parent_id='', is_subagent=0, tags='', messages=()):
    conn.execute(
        """INSERT INTO sessions(id, number, name, summary, agent, status, created_at, updated_at,
                                parent_id, is_subagent, message_count, tags)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (sid, number, f'sess-{number}', f'summary-{number}', agent, status, updated_at, updated_at,
         parent_id or None, is_subagent, len(messages), tags),
    )
    for seq, msg in enumerate(messages):
        role = msg['role']
        text = msg.get('text', '')
        parts = json.dumps(msg.get('parts', []))
        ts = msg.get('created_at', updated_at)
        ctail = 1 if msg.get('compaction_tail') else 0
        conn.execute(
            """INSERT INTO messages(session_id, role, parts, text_content, turn_index, created_at, sequence, compaction_tail)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
            (sid, role, parts, text, seq, ts, msg.get('sequence', seq), ctail),
        )
    conn.commit()


class FakeProvider:
    """Minimal local OpenAI Chat Completions streaming server for memory mine tests."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length', '0'))
                raw = self.rfile.read(length).decode('utf-8')
                body = json.loads(raw)
                outer.requests.append(body)
                reply = outer.handler_fn(len(outer.requests) - 1, body)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                chunks = []
                if 'tool_calls' in reply:
                    tc_deltas = []
                    for idx, tc in enumerate(reply['tool_calls']):
                        tc_deltas.append({
                            'index': idx,
                            'id': tc['id'],
                            'type': 'function',
                            'function': {
                                'name': tc['name'],
                                'arguments': json.dumps(tc['arguments']),
                            },
                        })
                    chunks.append({
                        'id': 'chatcmpl-1',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': tc_deltas}, 'finish_reason': None}],
                    })
                    chunks.append({
                        'id': 'chatcmpl-1',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                        'usage': {'prompt_tokens': 50, 'completion_tokens': 20, 'total_tokens': 70},
                    })
                else:
                    text = reply.get('content', 'done')
                    chunks.append({
                        'id': 'chatcmpl-1',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': text}, 'finish_reason': None}],
                    })
                    chunks.append({
                        'id': 'chatcmpl-1',
                        'object': 'chat.completion.chunk',
                        'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                        'usage': {'prompt_tokens': 40, 'completion_tokens': 5, 'total_tokens': 45},
                    })
                for chunk in chunks:
                    self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode('utf-8'))
                self.wfile.write(b'data: [DONE]\n\n')
                self.wfile.flush()

            def log_message(self, *_):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.server.server_port}/v1'

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def write_config(path, base_url, extra=''):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'default_provider: ollama\n'
        f'providers:\n'
        f'  ollama:\n'
        f'    type: openai_compatible\n'
        f'    base_url: "{base_url}"\n'
        f'    model: fixture-model\n'
        f'{extra}',
        encoding='utf-8',
    )


def run_cli(binary, root, cfg, mem_db, sess_db, *args, ok=True):
    env = dict(
        PATH='/usr/bin:/bin',
        HOME=str(root),
        XDG_CONFIG_HOME=str(root / 'cfg'),
        XDG_DATA_HOME=str(root / 'data'),
        TERM_LLM_SKIP_UPDATE_CHECK='1',
        TERM='dumb',
        LC_ALL='C.UTF-8',
    )
    argv = [binary, 'memory', 'mine', '--db', str(mem_db), '--session-db', str(sess_db), '--embed=false', *args]
    p = subprocess.run(argv, text=True, capture_output=True, cwd=root, env=env, timeout=20)
    assert (p.returncode == 0) == ok, (argv[1:], p.returncode, p.stdout, p.stderr)
    return p


def test_basic_mine_and_dry_run(binary):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'

        conn = make_sessions_db(sess_db)
        add_session(conn, 'sess-1', 1, agent='alpha', messages=[
            {'role': 'system', 'text': 'SYSTEM_PROMPT_EXCLUDED'},
            {'role': 'user', 'text': 'We use PostgreSQL 17 with pgvector for production search.'},
            {'role': 'assistant', 'text': 'Noted, PostgreSQL 17 with pgvector.',
             'parts': [{'Type': 'tool_call', 'ToolCall': {'ID': 'tc1', 'Name': 'read_file', 'ToolInfo': 'config.yaml'}}]},
            {'role': 'user', 'text': 'COMPACTION_EXCLUDED', 'compaction_tail': True},
        ])
        conn.close()

        def script(idx, body):
            if idx % 2 == 0:
                return {'tool_calls': [{'id': f'call_{idx}', 'name': 'memory_create_fragment',
                                        'arguments': {'path': 'infra/postgres.md',
                                                      'content': 'Production search uses PostgreSQL 17 with pgvector.'}}]}
            return {'content': 'done'}

        with FakeProvider(script) as prov:
            write_config(cfg, prov.base_url)

            # Dry run first: writes nothing to memory.db.
            dry = run_cli(binary, root, cfg, mem_db, sess_db, '--dry-run')
            assert 'Dry run mode: no database writes will be performed.' in dry.stdout, dry.stdout
            assert 'create=1' in dry.stdout, dry.stdout
            assert not mem_db.exists() or sqlite3.connect(mem_db).execute(
                "SELECT count(*) FROM memory_fragments").fetchone()[0] == 0

            # Verify excluded system/compaction_tail messages were NOT sent to provider.
            user_prompt = prov.requests[0]['messages'][1]['content']
            assert 'SYSTEM_PROMPT_EXCLUDED' not in user_prompt
            assert 'COMPACTION_EXCLUDED' not in user_prompt
            assert 'PostgreSQL 17' in user_prompt
            assert 'read_file' in user_prompt

            # Real mine: persists fragment, provenance, and cursor.
            prov.requests.clear()
            real = run_cli(binary, root, cfg, mem_db, sess_db, '--stats')
            assert 'create=1 update=0 skip=0 rejected=0' in real.stdout, real.stdout
            assert 'MEMORY MINE STATS' in real.stdout, real.stdout

            mc = sqlite3.connect(mem_db)
            row = mc.execute("SELECT agent, path, content, source FROM memory_fragments").fetchone()
            assert row == ('alpha', 'infra/postgres.md', 'Production search uses PostgreSQL 17 with pgvector.', 'mine'), row
            src = mc.execute("SELECT session_id, turn_start, turn_end FROM memory_fragment_sources").fetchone()
            assert src == ('sess-1', 0, 4), src
            st = mc.execute("SELECT session_id, agent, last_mined_offset FROM memory_mining_state").fetchone()
            assert st == ('sess-1', 'alpha', 4), st
            mc.close()

            # Second run should skip already-mined session without calling provider.
            prov.requests.clear()
            again = run_cli(binary, root, cfg, mem_db, sess_db)
            assert 'No sessions eligible for memory mining.' in again.stdout, again.stdout
            assert len(prov.requests) == 0, prov.requests


def test_protection_redaction_rejection_and_exclude_paths(binary):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'

        conn = make_sessions_db(sess_db)
        add_session(conn, 'sess-sec', 2, agent='alpha', messages=[
            {'role': 'user', 'text': 'My key is sk-1234567890abcdef and DB is postgres://alice:s3cr3t@db.local/app'},
            {'role': 'assistant', 'text': 'Store credential locations only.'},
        ])
        conn.close()

        # Pass 1: provider tries writing a secret and does NOT correct it -> batch fails, cursor retained!
        def bad_script(idx, body):
            if idx == 0:
                return {'tool_calls': [
                    {'id': 'c_excl', 'name': 'memory_create_fragment',
                     'arguments': {'path': 'private/notes.md', 'content': 'Excluded private note.'}},
                    {'id': 'c_sec', 'name': 'memory_create_fragment',
                     'arguments': {'path': 'auth/key.md', 'content': 'Token is sk-9999999999abcdef'}},
                ]}
            return {'content': 'done'}

        with FakeProvider(bad_script) as prov:
            write_config(cfg, prov.base_url, extra='memory:\n  exclude_paths:\n    - "private/**"\n')
            res = run_cli(binary, root, cfg, mem_db, sess_db, ok=False)
            assert 'rejected=1 (provider-key)' in res.stderr, res.stderr

            # Verify input secrets were redacted before reaching the provider.
            prompt0 = prov.requests[0]['messages'][1]['content']
            assert 'sk-1234567890abcdef' not in prompt0
            assert 's3cr3t' not in prompt0
            assert '[redacted]' in prompt0

            # Verify tool replies in turn 2 included exclude skip and provider-key rejection.
            tool_msgs = [m['content'] for m in prov.requests[1]['messages'] if m.get('role') == 'tool']
            assert any('exclude_paths' in m for m in tool_msgs), tool_msgs
            assert any('provider-key' in m for m in tool_msgs), tool_msgs

            # Neither fragment nor cursor should be saved!
            if mem_db.exists():
                mc = sqlite3.connect(mem_db)
                assert mc.execute("SELECT count(*) FROM memory_fragments").fetchone()[0] == 0
                assert mc.execute("SELECT count(*) FROM memory_mining_state").fetchone()[0] == 0
                mc.close()

        # Pass 2: provider retries a corrected write to the SAME path -> succeeds and advances cursor!
        def retry_script(idx, body):
            if idx == 0:
                return {'tool_calls': [{'id': 'c1', 'name': 'memory_create_fragment',
                                        'arguments': {'path': 'auth/key.md', 'content': 'Token is sk-9999999999abcdef'}}]}
            if idx == 1:
                return {'tool_calls': [{'id': 'c2', 'name': 'memory_create_fragment',
                                        'arguments': {'path': 'auth/key.md', 'content': 'Token lives in ~/.config/app/token'}}]}
            return {'content': 'done'}

        with FakeProvider(retry_script) as prov:
            write_config(cfg, prov.base_url, extra='memory:\n  exclude_paths:\n    - "private/**"\n')
            res = run_cli(binary, root, cfg, mem_db, sess_db, ok=True)
            assert 'create=1 update=0 skip=0 rejected=1 (provider-key)' in res.stdout, res.stdout
            mc = sqlite3.connect(mem_db)
            row = mc.execute("SELECT path, content FROM memory_fragments").fetchone()
            assert row == ('auth/key.md', 'Token lives in ~/.config/app/token'), row
            st = mc.execute("SELECT last_mined_offset FROM memory_mining_state WHERE session_id='sess-sec'").fetchone()
            assert st == (2,), st
            mc.close()


def test_evidence_windows_budgets_and_filtering(binary):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'

        recent_ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        conn = make_sessions_db(sess_db)
        add_session(conn, 'sess-win', 10, agent='alpha', updated_at='2026-06-05T15:00:00Z', messages=[
            {'role': 'user', 'text': 'EARLY_MSG', 'created_at': '2026-06-05T10:00:00Z', 'sequence': 0},
            {'role': 'user', 'text': 'IN_WINDOW_FACT', 'created_at': '2026-06-05T12:00:00Z', 'sequence': 1},
            {'role': 'user', 'text': 'AFTER_BOUNDARY_MSG', 'created_at': '2026-06-05T14:00:00Z', 'sequence': 2},
        ])
        add_session(conn, 'sess-active', 11, agent='alpha', status='active', updated_at=recent_ts, messages=[
            {'role': 'user', 'text': 'ACTIVE_SHOULD_SKIP', 'created_at': recent_ts},
        ])
        add_session(conn, 'sess-sub', 12, agent='alpha', parent_id='sess-win', is_subagent=1,
                    updated_at='2026-06-05T15:00:00Z', messages=[
            {'role': 'user', 'text': 'SUBAGENT_FACT', 'created_at': '2026-06-05T12:00:00Z'},
        ])
        add_session(conn, 'sess-tagged', 13, agent='alpha', tags='memory-mining',
                    updated_at='2026-06-05T15:00:00Z', messages=[
            {'role': 'user', 'text': 'TAGGED_SHOULD_SKIP', 'created_at': '2026-06-05T12:00:00Z'},
        ])
        conn.close()

        def script(idx, body):
            if idx % 2 == 0:
                return {'tool_calls': [{'id': f'w_{idx}', 'name': 'memory_create_fragment',
                                        'arguments': {'path': f'win/fact_{idx}.md', 'content': 'Windowed fact stored.'}}]}
            return {'content': 'done'}

        with FakeProvider(script) as prov:
            write_config(cfg, prov.base_url)

            # Invalid bounds rejected.
            run_cli(binary, root, cfg, mem_db, sess_db,
                    '--message-since', '2026-06-05T14:00:00Z', '--message-before', '2026-06-05T12:00:00Z', ok=False)
            run_cli(binary, root, cfg, mem_db, sess_db,
                    '--message-since', '2026-06-05T11:00:00Z', '--insights', ok=False)

            # Lossless prompt budget refusal in bounded mode: tiny budget must block without advancing cursor.
            blocked = run_cli(binary, root, cfg, mem_db, sess_db,
                              '--message-since', '2026-06-05T11:00:00Z',
                              '--message-before', '2026-06-05T13:00:00Z',
                              '--prompt-max-tokens', '50', ok=False)
            assert 'exceeds lossless prompt budget' in blocked.stderr, blocked.stderr
            assert len(prov.requests) == 0

            # Valid window: skips EARLY_MSG, includes IN_WINDOW_FACT, stops at AFTER_BOUNDARY_MSG,
            # skips active/subagent/tagged sessions.
            res = run_cli(binary, root, cfg, mem_db, sess_db,
                          '--message-since', '2026-06-05T11:00:00Z',
                          '--message-before', '2026-06-05T13:00:00Z')
            assert 'skipped_before=1 evidence_ranges=[{1 2}] upper_boundary=true next_offset=2' in res.stdout, res.stdout
            assert 'Message-bounded mode: skipping image mining phase' in res.stdout, res.stdout
            assert len(prov.requests) == 2, len(prov.requests)

            prompt = prov.requests[0]['messages'][1]['content']
            assert 'IN_WINDOW_FACT' in prompt
            assert 'EARLY_MSG' not in prompt
            assert 'AFTER_BOUNDARY_MSG' not in prompt
            assert 'ACTIVE_SHOULD_SKIP' not in prompt
            assert 'SUBAGENT_FACT' not in prompt
            assert 'TAGGED_SHOULD_SKIP' not in prompt

            # Check provenance recorded ONLY [1, 2) and cursor stopped at 2 (retaining sequence 2!).
            mc = sqlite3.connect(mem_db)
            src = mc.execute("SELECT session_id, turn_start, turn_end FROM memory_fragment_sources").fetchone()
            assert src == ('sess-win', 1, 2), src
            st = mc.execute("SELECT last_mined_offset FROM memory_mining_state WHERE session_id='sess-win'").fetchone()
            assert st == (2,), st
            mc.close()


def test_utf8_and_detector_matrix(binary):
    """Non-ASCII text must never crash, and built-in detectors must redact every secret family before provider calls."""
    samples = [
        ("utf8-plain", "naïve café plain text 日本語 🚀 İstanbul ß", "naïve café plain text 日本語 🚀 İstanbul ß"),
        ("utf8-with-key", "naïve café token sk-1234567890abcdef fin", "naïve café token [redacted] fin"),
        ("ghp-key", "token ghp_abcdefgh12345678 ok", "token [redacted] ok"),
        ("aws-key", "aws AKIAIOSFODNN7EXAMPLE ok", "aws [redacted] ok"),
        ("slack-key", "slack xoxb-1234567890-abcdef ok", "slack [redacted] ok"),
        ("gitlab-key", "gl glpat-abcdefgh12345678 ok", "gl [redacted] ok"),
        ("google-key", "g AIzaSyA1234567890123456789012345 ok", "g [redacted] ok"),
        ("pem-key", "-----BEGIN RSA PRIVATE KEY-----\nabc123\n-----END RSA PRIVATE KEY-----", "[redacted]"),
        ("auth-hdr", "Authorization: Bearer super_secret_token_value", "Authorization: [redacted]"),
        ("cookie-hdr", "Cookie: session=abc123secret", "Cookie: [redacted]"),
        ("curl-cookie", "curl -b sid=secretcookie https://example.com", "curl -b [redacted] https://example.com"),
        ("curl-user", "curl -u alice:s3cr3t https://example.com", "curl -u [redacted] https://example.com"),
        ("cli-user-ok", "docker run --user 1000:1000 alpine", "docker run --user 1000:1000 alpine"),
        ("cli-user-secret", "cli --user bob:mysecretpass run", "cli --user [redacted] run"),
        ("url-userinfo", "postgres://alice:s3cr3t@db.local:5432/app", "postgres://[redacted]@db.local:5432/app"),
        ("url-param", "https://api.example.com/v1?api_key=mysecret123&x=1", "https://api.example.com/v1?api_key=[redacted]&x=1"),
        ("named-cred", "api_key = top_secret_val_99", "api_key = [redacted]"),
        ("named-placeholder", "password: [redacted]", "password: [redacted]"),
        ("bearer-raw", "use Bearer AbCdEfGhIjKlMnOpQrStUvWxYz", "use Bearer [redacted]"),
    ]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'

        conn = make_sessions_db(sess_db)
        msgs = []
        for idx, (tag, raw, _) in enumerate(samples):
            msgs.append({'role': 'user', 'text': f"CASE[{tag}] {raw}", 'sequence': idx,
                         'created_at': f'2026-06-06T12:00:{idx:02d}Z'})
        add_session(conn, 'sess-matrix', 20, agent='alpha', updated_at='2026-06-06T12:05:00Z', messages=msgs)
        conn.close()

        with FakeProvider(lambda idx, body: {'content': 'done'}) as prov:
            write_config(cfg, prov.base_url)
            res = run_cli(binary, root, cfg, mem_db, sess_db)
            assert len(prov.requests) == 1, len(prov.requests)
            prompt = prov.requests[0]['messages'][1]['content']
            arr_start = prompt.index('[\n')
            arr_end = prompt.index('\n]\n', arr_start) + 2
            transcript = json.loads(prompt[arr_start:arr_end])
            texts = [entry['text'] for entry in transcript]
            for tag, _, expected in samples:
                needle = f"CASE[{tag}] {expected}"
                assert needle in texts, f"mismatch for {tag}: wanted {needle!r} in:\n{texts}"


def test_yaml_config_shapes_symlinks_and_custom_regex(binary):
    """Flow YAML, quoted keys, multi-line lists, symlinks, wrong-type refusal, and RE2 custom patterns."""
    # 1. Symlinked config.yaml with flow YAML + multi-line bracket list + quoted keys + RE2 patterns.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        dotfiles = root / 'dotfiles'
        dotfiles.mkdir()
        real_cfg = dotfiles / 'real-config.yaml'
        cfg_dir = root / 'cfg' / 'term-llm'
        cfg_dir.mkdir(parents=True)
        cfg_link = cfg_dir / 'config.yaml'

        conn = make_sessions_db(sess_db)
        add_session(conn, 'sess-re', 21, agent='alpha', updated_at='2026-06-06T13:00:00Z', messages=[
            {'role': 'user', 'text': 'R1=CORP-9876 R2=foobarbaz R3=ABBB R4=12345 R5=\nTOP-SECRET-42\nR6=PROJ-XYZ'},
        ])
        conn.close()

        with FakeProvider(lambda idx, body: {'content': 'done'}) as prov:
            # First test flow map YAML through symlink.
            real_cfg.write_text(
                f"default_provider: fixture\n"
                f"providers:\n"
                f"  fixture:\n"
                f"    type: openai_compatible\n"
                f"    base_url: {prov.base_url}\n"
                f"    api_key: dummy-key\n"
                f"    model: fixture-model\n"
                f"sessions:\n"
                f"  enabled: true\n"
                f'memory: {{secrets: {{patterns: ["CORP-[0-9]{{4}}"]}}}}\n',
                encoding='utf-8',
            )
            os.symlink(real_cfg, cfg_link)
            run_cli(binary, root, cfg_link, mem_db, sess_db, '--dry-run')
            assert len(prov.requests) == 1
            p0 = prov.requests[0]['messages'][1]['content']
            assert 'CORP-9876' not in p0 and 'R1=[redacted]' in p0, p0

            # Now test quoted keys + multi-line bracket list + all tricky RE2 patterns.
            real_cfg.write_text(
                f"default_provider: fixture\n"
                f"providers:\n"
                f"  fixture:\n"
                f"    type: openai_compatible\n"
                f"    base_url: {prov.base_url}\n"
                f"    api_key: dummy-key\n"
                f"    model: fixture-model\n"
                f"sessions:\n"
                f"  enabled: true\n"
                f'"memory":\n'
                f'  "secrets":\n'
                f'    "patterns": [\n'
                f'      "CORP-[0-9]{{4}}",\n'
                f'      "(foo|foobar)baz",\n'
                f'      "\\\\x41B+",\n'
                f'      "[[:digit:]]{{5}}",\n'
                f'      "(?m)^TOP-SECRET-[0-9]+$",\n'
                f'      "(?P<tok>PROJ-[A-Z]{{3}})"\n'
                f'    ]\n',
                encoding='utf-8',
            )
            run_cli(binary, root, cfg_link, mem_db, sess_db, '--dry-run')
            assert len(prov.requests) == 2
            p1 = prov.requests[1]['messages'][1]['content']
            for leaked in ['CORP-9876', 'foobarbaz', 'ABBB', '12345', 'TOP-SECRET-42', 'PROJ-XYZ']:
                assert leaked not in p1, f"{leaked!r} was not redacted:\n{p1}"
            for expected in ['R1=[redacted]', 'R2=[redacted]', 'R3=[redacted]', 'R4=[redacted]', 'R6=[redacted]']:
                assert expected in p1, f"missing {expected!r} in:\n{p1}"

            # Wrong type for patterns (scalar instead of list) must refuse to start before any provider call.
            real_cfg.write_text(
                f"default_provider: fixture\n"
                f"providers:\n"
                f"  fixture:\n"
                f"    type: openai_compatible\n"
                f"    base_url: {prov.base_url}\n"
                f"    api_key: dummy-key\n"
                f"    model: fixture-model\n"
                f"memory:\n"
                f"  secrets:\n"
                f'    patterns: "CORP-[0-9]{{4}}"\n',
                encoding='utf-8',
            )
            bad = run_cli(binary, root, cfg_link, mem_db, sess_db, '--dry-run', ok=False)
            assert len(prov.requests) == 2, "wrong-type patterns must not call provider"


def test_blood_strict_refusals_and_embed_warning(binary):
    """On Blood, unsupported \\p{Lu}+, --insights, and --embed-provider refuse before any provider call; default --embed warns."""
    if 'term-llm-go' in Path(binary).name:
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sess_db = root / 'sessions.db'
        mem_db = root / 'memory.db'
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        conn = make_sessions_db(sess_db)
        add_session(conn, 'sess-f', 22, agent='alpha', updated_at='2026-06-06T14:00:00Z', messages=[
            {'role': 'user', 'text': 'hello world'},
        ])
        conn.close()

        with FakeProvider(lambda idx, body: {'content': 'done'}) as prov:
            # 1. Unsupported \p{Lu}+ pattern must be refused with an error naming the entry.
            write_config(cfg, prov.base_url, 'memory:\n  secrets:\n    patterns:\n      - "\\\\p{Lu}+"\n')
            bad_pat = run_cli(binary, root, cfg, mem_db, sess_db, '--dry-run', ok=False)
            assert 'memory.secrets.patterns' in bad_pat.stderr, bad_pat.stderr
            assert len(prov.requests) == 0

            # 2. --insights fails before any provider call.
            write_config(cfg, prov.base_url)
            bad_ins = run_cli(binary, root, cfg, mem_db, sess_db, '--insights', ok=False)
            assert 'not available' in bad_ins.stderr, bad_ins.stderr
            assert len(prov.requests) == 0

            # 3. Unconfigured explicit --embed-provider fails when --embed is enabled.
            env = {
                'HOME': str(root),
                'XDG_CONFIG_HOME': str(root / 'cfg'),
                'XDG_DATA_HOME': str(root / 'data'),
                'PATH': os.environ.get('PATH', ''),
            }
            bad_emb = subprocess.run(
                [binary, 'memory', 'mine', '--db', str(mem_db), '--session-db', str(sess_db), '--embed-provider', 'nonexistent'],
                env=env, cwd=str(root), capture_output=True, text=True, timeout=30,
            )
            assert bad_emb.returncode != 0, (bad_emb.stdout, bad_emb.stderr)

            # 4. Default --embed (without --embed=false) warns on stderr when no embedding provider is configured.
            res = subprocess.run(
                [binary, 'memory', 'mine', '--db', str(mem_db), '--session-db', str(sess_db)],
                env=env, cwd=str(root), capture_output=True, text=True, timeout=30,
            )
            assert res.returncode == 0, res.stderr
            assert 'skipping EMBED phase' in res.stderr, res.stderr


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_basic_mine_and_dry_run(binary)
    test_protection_redaction_rejection_and_exclude_paths(binary)
    test_evidence_windows_budgets_and_filtering(binary)
    test_utf8_and_detector_matrix(binary)
    test_yaml_config_shapes_symlinks_and_custom_regex(binary)
    test_blood_strict_refusals_and_embed_warning(binary)
    print('OK: memory mine evidence windows, budgets, protection rules, UTF-8, YAML, regex, filtering, and dry run')
