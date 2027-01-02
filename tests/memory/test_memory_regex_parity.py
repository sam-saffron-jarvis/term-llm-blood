#!/usr/bin/env python3
"""Differential regex redaction parity tests for `term-llm memory mine` against Go RE2.

Always verifies named regression cases directly against the tested binary.
When GO_TERM_LLM is set, also sends hundreds of seeded random patterns and texts
through both binaries and fails whenever Blood accepts a pattern whose redacted
prompt differs from Go's (or accepts a pattern Go rejects).
"""
from concurrent.futures import ThreadPoolExecutor
import http.server
import json
import os
import random
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


NAMED_CASES = [
    ("flags-across-alt-top", r"(?i)corp-[0-9]+|acme-[0-9]+", "keep ACME-34 end", "keep [redacted] end"),
    ("flags-across-alt-group", r"(x|(?i)corp|acme)-2", "keep ACME-2 end", "keep [redacted] end"),
    ("flags-across-alt-dotall", r"(?s)q.r|a.b", "keep a\nb end", "keep [redacted] end"),
    ("flags-across-alt-multiline", r"(?m)^q$|^ab$", "z\nab\ny", "z\n[redacted]\ny"),
    ("flags-across-alt-tail", r"foo|(?i)bar|baz", "keep BAZ end", "keep [redacted] end"),
    ("quote-repeat-plus", r"\Qab\E+", "x abbb y", "x [redacted] y"),
    ("quote-repeat-brace", r"\Qab\E{2}", "x abb y", "x [redacted] y"),
    ("ungreedy-in-greedy-star", r"(?i)(?U:\.)(?U:[^[:digit:]]{0,2})*", "a.b._BAab 1ab", "a[redacted]b[redacted]_BAab 1ab"),
    ("alt-backtrack", r"(foo|foobar)baz", "x foobarbaz y", "x [redacted] y"),
    ("hex-escape", r"\x41B+", "x ABBB y", "x [redacted] y"),
    ("posix-digit", r"[[:digit:]]{5}", "pin 12345 ok", "pin [redacted] ok"),
    ("named-group", r"(?P<tok>PROJ-[A-Z]{3})", "tag PROJ-XYZ ok", "tag [redacted] ok"),
    ("utf8-plain", r"CORP-[0-9]{4}", "naïve café plain text", "naïve café plain text"),
]


class SharedFakeProvider:
    """Single loopback OpenAI-compatible SSE server recording prompts keyed by X-Case-Id or sequential."""

    def __init__(self):
        self._lock = threading.Lock()
        self.last_prompt_by_tag: dict[str, str] = {}
        self.count = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                prompt = body["messages"][-1]["content"]
                # Extract transcript JSON text
                a = prompt.index("[\n")
                b = prompt.index("\n]\n", a) + 2
                transcript = json.loads(prompt[a:b])
                txt = transcript[0]["text"]
                tag = self.path.strip("/").split("/")[0]
                with outer._lock:
                    outer.last_prompt_by_tag[tag] = txt
                    outer.count += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                chunk = {
                    "id": "c1",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
                }
                self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                self.wfile.flush()

        class ReuseThreadingTCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._srv = ReuseThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def base_url(self, tag: str) -> str:
        return f"http://127.0.0.1:{self.port}/{tag}/v1"

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


def make_sessions_db(path: Path, message_text: str) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE schema_version (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL);
        INSERT INTO schema_version VALUES(1, 87);
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, number INTEGER, name TEXT, summary TEXT,
            provider TEXT NOT NULL DEFAULT 'f', provider_key TEXT DEFAULT 'f',
            model TEXT NOT NULL DEFAULT 'm', mode TEXT DEFAULT 'chat',
            agent TEXT DEFAULT '', cwd TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL,
            archived BOOLEAN DEFAULT 0, pinned BOOLEAN DEFAULT 0,
            parent_id TEXT, is_subagent BOOLEAN DEFAULT 0, search BOOLEAN DEFAULT 0,
            tools TEXT DEFAULT '', mcp TEXT DEFAULT '',
            user_turns INTEGER DEFAULT 0, llm_turns INTEGER DEFAULT 0,
            tool_calls INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0,
            cached_input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
            last_total_tokens INTEGER DEFAULT 0, last_message_count INTEGER DEFAULT 0,
            message_count INTEGER DEFAULT 0, status TEXT DEFAULT 'complete', tags TEXT DEFAULT ''
        );
        CREATE INDEX idx_sessions_number ON sessions(number DESC);
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
            role TEXT NOT NULL, parts TEXT NOT NULL DEFAULT '[]', text_content TEXT,
            duration_ms INTEGER DEFAULT 0, turn_index INTEGER DEFAULT 0,
            created_at TIMESTAMP NOT NULL, sequence INTEGER NOT NULL, compaction_tail BOOLEAN DEFAULT 0
        );
        """
    )
    conn.execute(
        "INSERT INTO sessions(id, number, name, summary, agent, status, created_at, updated_at, message_count) "
        "VALUES('s1', 1, 'n', 's', 'a', 'complete', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 1)"
    )
    conn.execute(
        "INSERT INTO messages(session_id, role, text_content, created_at, sequence) "
        "VALUES('s1', 'user', ?, '2026-01-01T00:00:00Z', 0)",
        (message_text,),
    )
    conn.commit()
    conn.close()


def run_case(srv: SharedFakeProvider, binary: str, tag: str, pattern: str, text: str) -> tuple[bool, str]:
    """Returns (accepted, redacted_text_or_stderr)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        root = Path(td)
        cfg = root / "cfg" / "term-llm" / "config.yaml"
        cfg.parent.mkdir(parents=True)
        escaped_pat = pattern.replace("'", "''")
        cfg.write_text(
            f"default_provider: f\n"
            f"providers:\n"
            f"  f:\n"
            f"    type: openai_compatible\n"
            f"    base_url: {srv.base_url(tag)}\n"
            f"    api_key: dummy\n"
            f"    model: m\n"
            f"sessions:\n"
            f"  enabled: true\n"
            f"memory:\n"
            f"  secrets:\n"
            f"    disable: [all]\n"
            f"    patterns:\n"
            f"      - '{escaped_pat}'\n",
            encoding="utf-8",
        )
        sess_db = root / "sessions.db"
        mem_db = root / "memory.db"
        make_sessions_db(sess_db, text)
        env = {
            "HOME": str(root),
            "XDG_CONFIG_HOME": str(root / "cfg"),
            "XDG_DATA_HOME": str(root / "data"),
            "PATH": os.environ.get("PATH", ""),
        }
        r = subprocess.run(
            [binary, "memory", "mine", "--db", str(mem_db), "--session-db", str(sess_db), "--embed=false", "--dry-run"],
            env=env,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if r.returncode != 0:
            return False, r.stderr.strip()
        got = srv.last_prompt_by_tag.get(tag)
        if got is None:
            return False, f"no request sent (stdout={r.stdout!r}, stderr={r.stderr!r})"
        return True, got


def generate_random_cases(count: int, seed: int) -> list[tuple[str, str]]:
    rng = random.Random(seed)

    def gen_atom(depth: int) -> str:
        c = rng.random()
        if c < 0.35:
            return rng.choice(list("abcAB12_- é") + [r"\.", r"\-", "/", "ab", "foo"])
        if c < 0.60:
            return rng.choice([
                ".", r"\d", r"\w", r"\s", r"\D", r"\W", r"\S",
                "[a-c]", "[^a-c]", "[[:alpha:]]", "[^[:digit:]]",
                r"[\w-]", "[é-ü]", "[]a]", "[a-]", r"\x61", r"\x{e9}",
                r"[\d.]", r"\Qa.b\E", r"\b", r"\B", "^", "$", r"\A", r"\z",
            ])
        if depth > 2:
            return "b"
        opener = rng.choice([
            "(", "(?:", "(?i:", f"(?P<n{rng.randrange(10**6)}>",
            "(?s:", "(?U:", "(?m:", "(?i-s:",
        ])
        return opener + gen_alt(depth + 1) + ")"

    def gen_seq(depth: int) -> str:
        pieces = []
        for _ in range(rng.randint(1, 4)):
            a = gen_atom(depth)
            if rng.random() < 0.35:
                a += rng.choice(["*", "+", "?", "{2}", "{1,3}", "{2,}", "*?", "+?", "??", "{1,2}?", "{0,2}"])
            pieces.append(a)
        return "".join(pieces)

    def gen_alt(depth: int) -> str:
        return "|".join(gen_seq(depth) for _ in range(rng.choice([1, 1, 1, 2, 3])))

    def gen_text() -> str:
        toks = ["a", "b", "c", "A", "B", "1", "2", "_", "-", " ", "é", "ü", ".", "a.b", "foo", "foobar", "\n", "abc", "/", "ab ", "日"]
        return "Z1 " + "".join(rng.choice(toks) for _ in range(36)) + " Z2"

    return [(rng.choice(["", "", "", "(?i)", "(?m)", "(?s)"]) + gen_alt(0), gen_text()) for _ in range(count)]


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else str(Path("./term-llm").resolve())
    go_env = os.environ.get("GO_TERM_LLM", "").strip()
    go_bin = str(Path(go_env).resolve()) if go_env and Path(go_env).is_file() else ""
    if go_bin == binary:
        go_bin = ""

    seed = int(os.environ.get("REGEX_PARITY_SEED", "42"))
    count = int(os.environ.get("REGEX_PARITY_COUNT", "200"))

    srv = SharedFakeProvider()
    try:
        # 1. Always verify all named regression cases directly.
        for name, pat, text, expected in NAMED_CASES:
            ok, out = run_case(srv, binary, f"named-bl-{name}", pat, text)
            assert ok, f"named case {name} ({pat!r}) refused unexpectedly: {out}"
            assert out == expected, f"named case {name} ({pat!r}) on {text!r}: got {out!r}, want {expected!r}"
            if go_bin:
                gok, gout = run_case(srv, go_bin, f"named-go-{name}", pat, text)
                assert gok and gout == out, f"named case {name} Go vs Blood mismatch: go=({gok}, {gout!r}) bl=({ok}, {out!r})"

        # Also verify empty quote with quantifier is refused (matches Go RE2).
        ok_eq, _ = run_case(srv, binary, "named-empty-q", r"\Q\E+", "abc")
        assert not ok_eq, r"\Q\E+ must be refused"

        # 2. When GO_TERM_LLM is set, run seeded random differential fuzzing against Go.
        if go_bin:
            cases = generate_random_cases(count, seed)

            def check_one(item):
                idx, (pat, text) = item
                gok, gout = run_case(srv, go_bin, f"go-{seed}-{idx}", pat, text)
                bok, bout = run_case(srv, binary, f"bl-{seed}-{idx}", pat, text)
                return idx, pat, text, gok, gout, bok, bout

            diffs = []
            same = 0
            refused = 0
            with ThreadPoolExecutor(max_workers=8) as ex:
                for idx, pat, text, gok, gout, bok, bout in ex.map(check_one, enumerate(cases)):
                    if not bok:
                        refused += 1
                        continue
                    if not gok:
                        diffs.append((idx, "go-refused-blood-accepted", pat, text, gout, bout))
                    elif bout != gout:
                        diffs.append((idx, "redaction-diff", pat, text, gout, bout))
                    else:
                        same += 1

            assert not diffs, (
                f"found {len(diffs)} regex parity failure(s) (seed={seed}, count={count}):\n"
                + "\n".join(
                    f"  [{i}] {kind}: pat={pat!r} text={txt!r}\n    go={g!r}\n    bl={b!r}"
                    for i, kind, pat, txt, g, b in diffs[:10]
                )
            )
            print(f"ok: test_memory_regex_parity (seed={seed}, count={count}, same={same}, blood_refused={refused})")
        else:
            print(f"ok: test_memory_regex_parity (named cases={len(NAMED_CASES)}; set GO_TERM_LLM for differential fuzz)")
    finally:
        srv.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
