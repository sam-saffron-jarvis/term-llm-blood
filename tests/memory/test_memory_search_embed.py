#!/usr/bin/env python3
"""CLI tests for `memory mine --embed/--embed-provider` and `memory search --embed-provider`."""
from __future__ import annotations

import http.server
import json
import math
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def text_to_vector(text: str) -> list[float]:
    """Deterministic 10-dim semantic embedding where synonyms share axes without lexical overlap."""
    low = text.lower()
    v = [0.0] * 10
    # Axis 0: dogs / canines
    if any(k in low for k in ('dog', 'retriever', 'puppy', 'canine', 'bark', 'companion')):
        v[0] += 1.0
    # Axis 1: databases / storage
    if any(k in low for k in ('postgres', 'pgvector', 'sql', 'relational', 'database', 'storage')):
        v[1] += 1.0
    # Axis 2: astronomy / space
    if any(k in low for k in ('jupiter', 'orbit', 'planet', 'astronomy', 'telescope', 'cosmos')):
        v[2] += 1.0
    # Axis 3: cooking / baking
    if any(k in low for k in ('sourdough', 'yeast', 'oven', 'bread', 'baking', 'culinary')):
        v[3] += 1.0
    # Axis 8-9 (tail beyond 8-dim prefix): networking / tls
    if any(k in low for k in ('tls', 'certificate', 'cipher', 'handshake', 'https', 'encrypted')):
        v[8] += 0.8
        v[9] += 0.6
    norm = math.sqrt(sum(x * x for x in v))
    if norm == 0.0:
        v[4] = 1.0
        return v
    return [x / norm for x in v]


class FakeEmbedServer:
    """Loopback OpenAI-compatible /v1/embeddings server (plus /v1/chat/completions for mine)."""

    def __init__(self, chat_script=None):
        self.chat_script = chat_script
        self.embed_requests = []
        self.chat_requests = []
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
                raw = self.rfile.read(length)
                body = json.loads(raw.decode('utf-8'))

                if self.path.endswith('/embeddings'):
                    parent.embed_requests.append(body)
                    inputs = body.get('input', [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    model = body.get('model', 'fake-embed-1')
                    data = [
                        {'object': 'embedding', 'index': i, 'embedding': text_to_vector(t)}
                        for i, t in enumerate(inputs)
                    ]
                    resp = {'object': 'list', 'model': model, 'data': data}
                    payload = json.dumps(resp).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if self.path.endswith('/chat/completions'):
                    idx = len(parent.chat_requests)
                    parent.chat_requests.append(body)
                    spec = parent.chat_script(idx, body) if parent.chat_script else {'content': 'done'}
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    chunks = []
                    if spec.get('tool_calls'):
                        tc_deltas = [
                            {
                                'index': i,
                                'id': tc['id'],
                                'type': 'function',
                                'function': {
                                    'name': tc['name'],
                                    'arguments': json.dumps(tc['arguments']),
                                },
                            }
                            for i, tc in enumerate(spec['tool_calls'])
                        ]
                        chunks.append({
                            'id': f'chatcmpl-{idx}',
                            'object': 'chat.completion.chunk',
                            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': tc_deltas}, 'finish_reason': None}],
                        })
                        chunks.append({
                            'id': f'chatcmpl-{idx}',
                            'object': 'chat.completion.chunk',
                            'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}],
                            'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30},
                        })
                    else:
                        chunks.append({
                            'id': f'chatcmpl-{idx}',
                            'object': 'chat.completion.chunk',
                            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': spec.get('content', 'done')}, 'finish_reason': None}],
                        })
                        chunks.append({
                            'id': f'chatcmpl-{idx}',
                            'object': 'chat.completion.chunk',
                            'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                            'usage': {'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 25},
                        })
                    for chunk in chunks:
                        self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode('utf-8'))
                    self.wfile.write(b'data: [DONE]\n\n')
                    self.wfile.flush()
                    return

                self.send_response(404)
                self.end_headers()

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


def make_env(root: Path) -> dict[str, str]:
    return {
        'PATH': '/usr/bin:/bin',
        'HOME': str(root),
        'XDG_CONFIG_HOME': str(root / 'cfg'),
        'XDG_DATA_HOME': str(root / 'data'),
        'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        'TERM': 'dumb',
        'LC_ALL': 'C.UTF-8',
    }


def write_config(path: Path, base_url: str, *, default_embed: str = '', extra: str = ''):
    path.parent.mkdir(parents=True, exist_ok=True)
    embed_default = f'  provider: {default_embed}\n' if default_embed else ''
    path.write_text(
        f'default_provider: fixture\n'
        f'providers:\n'
        f'  fixture:\n'
        f'    type: openai_compatible\n'
        f'    base_url: {base_url}\n'
        f'    api_key: dummy-key\n'
        f'    model: fixture-model\n'
        f'embed:\n'
        f'{embed_default}'
        f'  providers:\n'
        f'    localemb:\n'
        f'      type: openai_compatible\n'
        f'      base_url: {base_url}\n'
        f'      api_key: embed-key\n'
        f'      model: fake-embed-1\n'
        f'{extra}',
        encoding='utf-8',
    )


def make_sessions_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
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
        INSERT INTO sessions(id, number, name, summary, agent, status, created_at, updated_at, message_count)
        VALUES ('sess-1', 1, 'sess-1', 'summary-1', 'alpha', 'complete', '2026-06-06T12:00:00Z', '2026-06-06T12:05:00Z', 1);
        INSERT INTO messages(session_id, role, parts, text_content, created_at, sequence)
        VALUES ('sess-1', 'user', '[{"Type":"text","Text":"Remember our golden retriever and TLS handshake notes."}]',
                'Remember our golden retriever and TLS handshake notes.', '2026-06-06T12:01:00Z', 0);
    """)
    conn.commit()
    conn.close()


def run_cmd(binary: str, root: Path, *args: str, ok: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        [binary, *args],
        env=make_env(root),
        cwd=root,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert (p.returncode == 0) == ok, (args, p.returncode, p.stdout, p.stderr)
    return p


def test_mine_embed_and_hybrid_search(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        mem_db = root / 'memory.db'
        sess_db = root / 'sessions.db'
        make_sessions_db(sess_db)

        def chat_script(idx, body):
            if idx == 0:
                return {
                    'tool_calls': [
                        {
                            'id': 'c1',
                            'name': 'memory_create_fragment',
                            'arguments': {
                                'path': 'pets/dog.md',
                                'content': 'Golden retriever enjoys fetching tennis balls in the park.',
                            },
                        },
                        {
                            'id': 'c2',
                            'name': 'memory_create_fragment',
                            'arguments': {
                                'path': 'infra/network.md',
                                'content': 'Production ingress uses TLS 1.3 handshake with strong cipher suites.',
                            },
                        },
                        {
                            'id': 'c3',
                            'name': 'memory_create_fragment',
                            'arguments': {
                                'path': 'kitchen/bread.md',
                                'content': 'Sourdough starter ferments overnight before oven baking.',
                            },
                        },
                    ],
                }
            return {'content': 'done'}

        with FakeEmbedServer(chat_script=chat_script) as srv:
            # Configure exclude_paths and a custom secret pattern to verify embed sanitization & exclusion.
            write_config(
                cfg,
                srv.base_url,
                extra=(
                    'memory:\n'
                    '  exclude_paths:\n'
                    '    - "private/**"\n'
                    '  secrets:\n'
                    '    patterns:\n'
                    '      - "CORP-[0-9]{4}"\n'
                ),
            )

            # Seed an excluded fragment and a fragment with a secret BEFORE mining.
            run_cmd(
                binary, root, 'memory', 'fragments', 'add',
                '--db', str(mem_db), '--agent', 'alpha',
                'private/vault.md', '--content', 'Jupiter orbit telescope secret notes.',
            )
            run_cmd(
                binary, root, 'memory', 'fragments', 'add',
                '--db', str(mem_db), '--agent', 'alpha',
                'notes/db.md', '--content', 'Relational storage uses pgvector with token CORP-4242.',
            )

            # 1. Run `memory mine --embed-provider localemb` (embed enabled by default).
            res = run_cmd(
                binary, root, 'memory', 'mine',
                '--db', str(mem_db), '--session-db', str(sess_db),
                '--embed-provider', 'localemb',
            )
            assert 'embedded 4 fragments' in res.stdout, (res.stdout, res.stderr)
            assert len(srv.embed_requests) >= 1

            # Verify excluded fragment was never sent to embed server, and CORP-4242 was redacted.
            sent_texts = []
            for req in srv.embed_requests:
                inp = req.get('input', [])
                sent_texts.extend([inp] if isinstance(inp, str) else inp)
            joined = '\n'.join(sent_texts)
            assert 'Jupiter orbit' not in joined, f'excluded fragment leaked to embedder: {joined}'
            assert 'CORP-4242' not in joined, f'secret leaked to embedder: {joined}'
            assert '[redacted]' in joined, f'expected redaction marker in embedder payload: {joined}'

            # Verify SQLite memory_embeddings stores Go binary float64 blob format + search metadata.
            conn = sqlite3.connect(str(mem_db))
            rows = conn.execute(
                'SELECT f.path, e.provider, e.model, e.dimensions, e.vector, e.search_prefix_0, e.search_tail_norm, e.search_vector_norm '
                'FROM memory_embeddings e JOIN memory_fragments f ON f.id = e.fragment_id ORDER BY f.path'
            ).fetchall()
            conn.close()
            paths = [r[0] for r in rows]
            assert paths == ['infra/network.md', 'kitchen/bread.md', 'notes/db.md', 'pets/dog.md'], paths
            for path, prov, mod, dims, blob, p0, tail_norm, vec_norm in rows:
                assert prov == 'localemb'
                assert mod == 'fake-embed-1'
                assert dims == 10
                assert isinstance(blob, (bytes, bytearray))
                assert blob[:8] == b'tllmf64\x01', f'unexpected magic for {path}: {blob[:8]!r}'
                hdr_dims = struct.unpack('<I', blob[8:12])[0]
                assert hdr_dims == 10
                assert len(blob) == 12 + 10 * 8
                assert abs(vec_norm - 1.0) < 1e-6, (path, vec_norm)
                if path == 'infra/network.md':
                    # Tail dimensions (indices 8, 9) must have tail_norm == 1.0
                    assert abs(tail_norm - 1.0) < 1e-6, (path, tail_norm)
                if path == 'pets/dog.md':
                    assert abs(p0 - 1.0) < 1e-6, (path, p0)

            # 2. Second mine with same embed provider embeds 0 fragments (idempotent).
            res2 = run_cmd(
                binary, root, 'memory', 'mine',
                '--db', str(mem_db), '--session-db', str(sess_db),
                '--embed-provider', 'localemb',
            )
            assert 'embedded 0 fragments' in res2.stdout, res2.stdout

            # 3. Semantic vector search: query has ZERO lexical overlap with pets/dog.md!
            #    "canine companion" -> axis 0 -> matches "Golden retriever..." (pets/dog.md)
            s_dog = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--json',
                'canine companion',
            )
            hits = json.loads(s_dog.stdout)
            assert len(hits) >= 1, hits
            assert hits[0]['path'] == 'pets/dog.md', hits
            assert hits[0]['agent'] == 'alpha'
            assert hits[0]['score'] >= 0.69, hits

            # 4. Semantic search matching tail dimensions (indices 8 & 9 beyond 8-dim prefix!) + --touch.
            s_tls = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--touch', '--json',
                'encrypted https certificate',
            )
            tls_hits = json.loads(s_tls.stdout)
            assert len(tls_hits) >= 1 and tls_hits[0]['path'] == 'infra/network.md', tls_hits

            conn = sqlite3.connect(str(mem_db))
            ac, at = conn.execute(
                "SELECT access_count, accessed_at FROM memory_fragments WHERE path = 'infra/network.md'"
            ).fetchone()
            conn.close()
            assert ac == 1 and at, (ac, at)

            # 5. --bm25-only skips the embedding server completely (0 new requests).
            before_reqs = len(srv.embed_requests)
            s_bm25 = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--bm25-only', '--json',
                'canine companion',
            )
            assert len(srv.embed_requests) == before_reqs, 'bm25-only must not call embed server'
            assert json.loads(s_bm25.stdout) == [], s_bm25.stdout

            # 6. Explicit unknown --embed-provider fails non-zero.
            bad = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--embed-provider', 'nonexistent',
                'canine companion',
                ok=False,
            )
            assert bad.returncode != 0

            # 7. Without embed.provider configured and no --embed-provider, falls back to BM25 with warning.
            s_fb = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha', '--json',
                'sourdough',
            )
            assert 'falling back to BM25-only search' in s_fb.stderr, s_fb.stderr
            fb_hits = json.loads(s_fb.stdout)
            assert len(fb_hits) == 1 and fb_hits[0]['path'] == 'kitchen/bread.md', fb_hits

            # 8. With default embed.provider in config.yaml, hybrid search runs without --embed-provider flag.
            write_config(cfg, srv.base_url, default_embed='localemb')
            s_def = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha', '--json',
                'culinary yeast',
            )
            def_hits = json.loads(s_def.stdout)
            assert len(def_hits) >= 1 and def_hits[0]['path'] == 'kitchen/bread.md', def_hits


def test_cross_binary_embedding_interchange(binary: str):
    go_bin = os.environ.get('GO_TERM_LLM', '')
    if not go_bin or not Path(go_bin).is_file() or Path(binary).resolve() == Path(go_bin).resolve():
        return
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        mem_db = root / 'memory.db'
        sess_db = root / 'sessions.db'
        make_sessions_db(sess_db)

        with FakeEmbedServer() as srv:
            write_config(cfg, srv.base_url, default_embed='localemb')
            run_cmd(
                binary, root, 'memory', 'fragments', 'add',
                '--db', str(mem_db), '--agent', 'alpha',
                'space/planet.md', '--content', 'Jupiter orbits the sun every twelve years.',
            )
            # Blood embeds the fragment into SQLite.
            run_cmd(
                binary, root, 'memory', 'mine',
                '--db', str(mem_db), '--session-db', str(sess_db),
                '--embed-provider', 'localemb',
            )
            # Go searches the Blood-written binary embedding vector!
            go_res = run_cmd(
                go_bin, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--json',
                'cosmos astronomy',
            )
            go_hits = json.loads(go_res.stdout)
            assert len(go_hits) >= 1 and go_hits[0]['path'] == 'space/planet.md', go_hits

            # Go adds and embeds another fragment, then Blood searches it!
            run_cmd(
                go_bin, root, 'memory', 'fragments', 'add',
                '--db', str(mem_db), '--agent', 'alpha',
                'pets/pup.md', '--content', 'Friendly puppy barks happily.',
            )
            run_cmd(
                go_bin, root, 'memory', 'mine',
                '--db', str(mem_db), '--session-db', str(sess_db),
                '--embed-provider', 'localemb',
            )
            bl_res = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--json',
                'canine companion',
            )
            bl_hits = json.loads(bl_res.stdout)
            assert len(bl_hits) >= 1 and bl_hits[0]['path'] == 'pets/pup.md', bl_hits


def encode_go_f64_blob(vec: list[float]) -> tuple[bytes, list[float], float, float]:
    """Encode float64 vector in Go's exact tllmf64\\x01 binary wire format + search metadata."""
    buf = bytearray(b'tllmf64\x01')
    buf.extend(struct.pack('<I', len(vec)))
    buf.extend(struct.pack(f'<{len(vec)}d', *vec))
    prefix = [vec[i] if i < len(vec) else 0.0 for i in range(8)]
    vec_norm = math.sqrt(sum(v * v for v in vec))
    tail_norm = math.sqrt(sum(v * v for v in vec[8:]))
    return bytes(buf), prefix, tail_norm, vec_norm


def test_large_store_2000_fragments_1536_dims(binary: str):
    """2,050 fragments x 1,536-dim vectors must succeed via paged scan and match Go path order."""
    dims = 1536
    query_vec = [0.0] * dims
    query_vec[0] = 1.0

    class ScaleEmbedServer(FakeEmbedServer):
        def __enter__(self):
            parent = self

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def do_POST(self):
                    length = int(self.headers.get('Content-Length', '0'))
                    body = json.loads(self.rfile.read(length).decode('utf-8'))
                    if self.path.endswith('/chat/completions'):
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.end_headers()
                        for chunk in (
                            {'id': 'c1', 'object': 'chat.completion.chunk', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'done'}, 'finish_reason': None}]},
                            {'id': 'c1', 'object': 'chat.completion.chunk', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
                        ):
                            self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode('utf-8'))
                        self.wfile.write(b'data: [DONE]\n\n')
                        self.wfile.flush()
                        return
                    parent.embed_requests.append(body)
                    inputs = body.get('input', [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    data = [
                        {'object': 'embedding', 'index': i, 'embedding': query_vec}
                        for i in range(len(inputs))
                    ]
                    payload = json.dumps({
                        'object': 'list',
                        'model': body.get('model', 'fake-embed-1'),
                        'data': data,
                    }).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

            self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            port = self.server.server_address[1]
            self.base_url = f'http://127.0.0.1:{port}/v1'
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
            return self

    def make_unit_vec(cos_sim: float, orth_idx: int) -> list[float]:
        v = [0.0] * dims
        v[0] = cos_sim
        rem = math.sqrt(max(0.0, 1.0 - cos_sim * cos_sim))
        v[orth_idx] = rem
        return v

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        mem_db = root / 'memory.db'
        sess_db = root / 'sessions.db'
        make_sessions_db(sess_db)

        # Initialize v12 schema via CLI, then bulk-populate 2,050 fragments x 1,536-dim vectors.
        run_cmd(
            binary, root, 'memory', 'fragments', 'add',
            '--db', str(mem_db), '--agent', 'alpha',
            'seed/init.md', '--content', 'Initial seed fragment.',
        )

        # Special high-scoring fragments (>0.35), placed across early/middle/late rowids,
        # with distinct scores so Go's MMR ordering is 100% deterministic.
        special = {
            10: ('top/rank1.md', make_unit_vec(0.96, 100), '2026-06-01T10:00:00Z'),
            750: ('top/rank2.md', make_unit_vec(0.92, 200), '2026-06-01T08:00:00Z'),
            1400: ('top/rank3.md', make_unit_vec(0.88, 201), '2026-06-02T12:00:00Z'),
            1800: ('top/rank4.md', make_unit_vec(0.84, 300), '2026-06-01T09:00:00Z'),
            1950: ('top/rank5.md', make_unit_vec(0.78, 400), '2026-06-01T09:00:00Z'),
            2040: ('top/rank6.md', make_unit_vec(0.72, 500), '2026-06-01T09:00:00Z'),
        }
        # Pre-build a few reusable background blobs (cosine ~0.10..0.30) to keep setup fast (<0.5s).
        bg_blobs = [encode_go_f64_blob(make_unit_vec(0.10 + (k % 10) * 0.02, 16 + (k % 1500))) for k in range(20)]

        conn = sqlite3.connect(str(mem_db))
        frag_rows = []
        emb_rows = []
        for i in range(2050):
            fid = f'scale-frag-{i:04d}'
            if i in special:
                path, vec, ts = special[i]
                blob, prefix, tail_norm, vec_norm = encode_go_f64_blob(vec)
            else:
                path = f'bulk/item-{i:04d}.md'
                ts = '2026-05-01T00:00:00Z'
                blob, prefix, tail_norm, vec_norm = bg_blobs[i % len(bg_blobs)]
            content = f'Bulk synthetic note number {i} unrelated to query words.'
            frag_rows.append((fid, 'alpha', path, content, 'mine', ts, ts, 1.0, 0))
            emb_rows.append((
                fid, 'localemb', 'fake-embed-1', dims, blob,
                prefix[0], prefix[1], prefix[2], prefix[3],
                prefix[4], prefix[5], prefix[6], prefix[7],
                tail_norm, vec_norm, ts,
            ))
        conn.executemany(
            'INSERT INTO memory_fragments(id, agent, path, content, source, created_at, updated_at, decay_score, pinned) '
            'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)',
            frag_rows,
        )
        conn.executemany(
            'INSERT INTO memory_embeddings(fragment_id, provider, model, dimensions, vector, '
            'search_prefix_0, search_prefix_1, search_prefix_2, search_prefix_3, '
            'search_prefix_4, search_prefix_5, search_prefix_6, search_prefix_7, '
            'search_tail_norm, search_vector_norm, embedded_at) '
            'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            emb_rows,
        )
        conn.commit()
        conn.close()

        with ScaleEmbedServer() as srv:
            write_config(cfg, srv.base_url, default_embed='localemb')
            res = run_cmd(
                binary, root, 'memory', 'search',
                '--db', str(mem_db), '--agent', 'alpha',
                '--embed-provider', 'localemb', '--limit', '6', '--json',
                'completely orthogonal probe',
            )
            hits = json.loads(res.stdout)
            paths = [h['path'] for h in hits]
            assert len(hits) == 6, hits
            assert all(h['score'] >= 0.35 for h in hits), hits
            assert paths[0] == 'top/rank1.md', paths
            assert set(paths) == {
                'top/rank1.md', 'top/rank2.md', 'top/rank3.md',
                'top/rank4.md', 'top/rank5.md', 'top/rank6.md',
            }, paths

            go_bin = os.environ.get('GO_TERM_LLM', '')
            if go_bin and Path(go_bin).is_file() and Path(binary).resolve() != Path(go_bin).resolve():
                go_res = run_cmd(
                    go_bin, root, 'memory', 'search',
                    '--db', str(mem_db), '--agent', 'alpha',
                    '--embed-provider', 'localemb', '--limit', '6', '--json',
                    'completely orthogonal probe',
                )
                go_hits = json.loads(go_res.stdout)
                go_paths = [h['path'] for h in go_hits]
                assert paths == go_paths, f'Blood vs Go path order mismatch on 2050x1536 store: {paths} != {go_paths}'

            # Also verify `memory mine --embed-provider localemb` embeds the 1 unembedded seed fragment
            # without overflowing the SQLite reply buffer on a 2,051-fragment store.
            mine_res = run_cmd(
                binary, root, 'memory', 'mine',
                '--db', str(mem_db), '--session-db', str(sess_db),
                '--embed-provider', 'localemb',
            )
            assert 'embedded 1 fragments' in mine_res.stdout, (mine_res.stdout, mine_res.stderr)


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_mine_embed_and_hybrid_search(binary)
    test_cross_binary_embedding_interchange(binary)
    test_large_store_2000_fragments_1536_dims(binary)
    print('OK: memory mine --embed/--embed-provider and memory search hybrid BM25+vector+MMR')
