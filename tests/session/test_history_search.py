#!/usr/bin/env python3
"""Literal visible-text search over real ask sessions.

Run: python3 -B tests/session/test_history_search.py ./term-llm
"""

import hashlib
import re
import sys
import unittest

from chatgpt_driver import GPT


SESSION_ROW = r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b"

# Each entry is saved by one real, successful `ask` process (one session).
SEEDS = (
    (
        "Multiword sample ALPHA BETA with MixedCase Needle.",
        "Sentence contains alpha beta only here.",
    ),
    (
        "alpha appears first here.",
        "beta appears later separately.",
    ),
    (
        "Punctuation 100%_done's stays literal.",
        "Second line adds 50% and done for checks.",
    ),
    (
        "Unicode exact café 東京 plus ☃.",
        "Réponse naïve Straße 東京.",
    ),
    (
        "groupneedle promptside marker.",
        "groupneedle answerside marker.",
    ),
)


def store_snapshot(store_dir, db):
    stat = db.stat()
    return {
        "sha256": hashlib.sha256(db.read_bytes()).hexdigest(),
        "mode": stat.st_mode & 0o7777,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "entries": sorted(path.name for path in store_dir.iterdir()),
        "dir_mtime_ns": store_dir.stat().st_mtime_ns,
    }


class SessionSearch(unittest.TestCase):
    maxDiff = None

    def test_search_is_literal_ascii_folded_grouped_and_read_only(self):
        with GPT() as fixture:
            fixture.env.update({
                f"XDG_{kind.upper()}_HOME": str(fixture.root / f".{kind}")
                for kind in ("data", "cache", "state")
            })
            store_dir = fixture.root / "sessions"
            store_dir.mkdir(mode=0o700)
            store_dir.chmod(0o700)
            db = store_dir / "history.db"

            fixture.turns = [reply for _, reply in SEEDS]
            for question, reply in SEEDS:
                saved = fixture.run("ask", "--session-db", str(db), question)
                self.assertEqual(saved.returncode, 0, saved.stderr)
                self.assertIn(reply.encode("utf-8"), saved.stdout)

            self.assertEqual(len(fixture.requests), len(SEEDS))
            self.assertTrue(db.is_file(), "completed asks did not create the DB")
            self.assertEqual(
                sorted(path.name for path in store_dir.iterdir()),
                ["history.db"],
                "save left a sidecar beside the session DB",
            )

            before = store_snapshot(store_dir, db)
            traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))

            def read(*args):
                # GPT.run launches a fresh CLI process and waits for it to exit.
                result = fixture.run("--session-db", str(db), "sessions", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b"", f"sessions {args[0]} wrote stderr")
                self.assertEqual(
                    (fixture.gets, len(fixture.headers), len(fixture.requests)),
                    traffic,
                    f"sessions {args[0]} contacted the provider",
                )
                return result.stdout.decode("utf-8")

            listing = read("list")
            rows = [(int(number), session_id)
                    for number, session_id in re.findall(SESSION_ROW, listing)]
            ids = dict(rows)
            self.assertEqual(len(rows), len(SEEDS), listing)
            self.assertEqual(len(ids), len(rows), f"duplicate session rows: {listing}")
            self.assertEqual(set(ids), set(range(1, len(SEEDS) + 1)), listing)

            def hit(name, number, words, snippets=(), any_of=()):
                with self.subTest(case=name):
                    out = read("search", *words)
                    self.assertEqual(
                        re.findall(SESSION_ROW, out),
                        [(str(number), ids[number])],
                        out,
                    )
                    for other, session_id in ids.items():
                        if other != number:
                            self.assertNotIn(session_id, out, f"unexpected session #{other}")
                    self.assertIn("ask/chatgpt", out)
                    for snippet in snippets:
                        self.assertIn(snippet, out)
                    if any_of:
                        self.assertTrue(any(snippet in out for snippet in any_of), out)

            def miss(name, words):
                with self.subTest(case=name):
                    out = read("search", *words)
                    self.assertEqual(out, "No results found.\n", out)
                    self.assertEqual(re.findall(SESSION_ROW, out), [], out)
                    for session_id in ids.values():
                        self.assertNotIn(session_id, out)

            # Multiword argv is one literal, ASCII-case-insensitive substring.
            hit("multiword against a mixed-case field", 1, ("alpha", "beta"),
                any_of=("ALPHA BETA", "alpha beta"))
            hit("multiword uppercase query", 1, ("ALPHA", "BETA"),
                any_of=("ALPHA BETA", "alpha beta"))
            hit("ascii case folding", 1, ("MIXEDCASE", "NEEDLE"),
                snippets=("MixedCase Needle",))
            hit("assistant-only multiword", 2, ("later", "separately"),
                snippets=("beta appears later separately",))

            # Literal punctuation, SQL LIKE metacharacters and SQL operands.
            hit("literal percent underscore apostrophe", 3, ("100%_done's",),
                snippets=("100%_done's",))
            hit("literal percent underscore", 3, ("%_",), snippets=("%_done's",))
            hit("literal apostrophe phrase", 3, ("done's",), snippets=("done's",))
            hit("literal percent answer", 3, ("50%",), snippets=("50%",))
            hit("single percent is literal", 3, ("%",), snippets=("%",))
            hit("single underscore is literal", 3, ("_",), snippets=("_",))
            hit("single apostrophe is literal", 3, ("'",), snippets=("'",))
            miss("underscore is not a wildcard", ("d_ne",))
            miss("percent is not a wildcard before done", ("%done%",))
            miss("percent is not a wildcard between words", ("alpha%beta",))
            miss("fields are not concatenated", ("50%_done's",))
            miss("sql boolean operand", ("' OR 1=1 --",))
            miss("sql quoted boolean operand", ("' OR '1'='1",))
            miss("sql wildcard boolean operand", ("%' OR '1'='1",))
            miss("sql union operand", ("x' UNION SELECT id FROM blood_sessions --",))
            miss("sql stacked statement operand", ("1); DROP TABLE blood_sessions; --",))
            miss("metadata is not visible search text", ("chatgpt",))

            # Exact UTF-8 substrings: ASCII folds, non-ASCII bytes do not.
            hit("exact utf8 substring", 4, ("café",), snippets=("café",))
            hit("ascii fold with exact non-ascii suffix", 4, ("CAFé",),
                snippets=("café",))
            hit("multiword ascii fold plus utf8", 4, ("CAFé", "東京"),
                snippets=("café 東京",))
            hit("exact cjk substring", 4, ("東京",), snippets=("東京",))
            hit("exact symbol substring", 4, ("☃",), snippets=("☃",))
            hit("ascii fold with exact non-ascii prefix", 4, ("NAïVE",),
                snippets=("naïve",))
            hit("exact utf8 answer", 4, ("Straße",), snippets=("Straße",))
            miss("non-ascii case is not folded", ("CAFÉ",))
            miss("different cjk codepoints do not match", ("东京",))
            miss("non-ascii uppercase is not folded", ("NAÏVE",))
            miss("sharp s does not case-expand", ("STRASSE",))
            miss("no unicode normalization", ("cafe\u0301",))
            miss("utf8 words must be contiguous in order", ("東京 café",))

            # One row per session even when both visible sides of its turn match.
            hit("grouping one row per session", 5, ("groupneedle",),
                snippets=("groupneedle",))
            hit("grouping under ascii folding", 5, ("GROUPNEEDLE",),
                snippets=("groupneedle",))

            miss("unmatched token", ("no-such-token-404",))
            miss("one present word is not enough", ("alpha", "gamma"))

            self.assertEqual(
                (fixture.gets, len(fixture.headers), len(fixture.requests)),
                traffic,
                "a session query contacted the provider",
            )
            self.assertEqual(store_snapshot(store_dir, db), before,
                             "session queries modified the store")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
