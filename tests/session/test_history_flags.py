#!/usr/bin/env python3
"""Session flag scanning across ask, chat and sessions.

Run with: python3 -B tests/session/test_history_flags.py ./term-llm [unittest options].
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

from chatgpt_driver import GPT


QUESTION = "What did the synthetic orchard report?"
REPLY = "HELLO-GPT"
SESSION_ROW = re.compile(r"#([1-9][0-9]*)\b[^\n]*\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b")
SIDECARS = ("-journal", "-wal", "-shm")


def tree(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


def sidecar_paths(db: Path) -> list[Path]:
    return [db.with_name(db.name + suffix) for suffix in SIDECARS]


class SessionFlags(unittest.TestCase):
    maxDiff = None

    def provider_state(self, fixture):
        return fixture.gets, len(fixture.requests), len(fixture.headers)

    def ask_baseline(self, fixture):
        fixture.turns = [REPLY] * 40
        before = len(fixture.requests)
        proc = fixture.run("ask", QUESTION)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(fixture.requests), before + 1, "baseline ask did not complete once")
        self.assertIn(REPLY.encode(), proc.stdout)
        return proc

    def assert_saved(self, db: Path):
        self.assertTrue(db.is_file(), f"missing session database: {db.name}")
        for path in sidecar_paths(db):
            self.assertFalse(os.path.lexists(path), f"unexpected sidecar: {path.name}")

    def assert_no_sidecars(self, db: Path):
        for path in sidecar_paths(db):
            self.assertFalse(os.path.lexists(path), f"unexpected sidecar: {path.name}")

    def list_ids(self, fixture, db, placement: int = 0):
        before = self.provider_state(fixture)
        variants = (
            ("--session-db", str(db), "sessions", "list"),
            ("--session-db=" + str(db), "sessions", "list"),
            ("sessions", "--session-db", str(db), "list"),
            ("sessions", "--session-db=" + str(db), "list"),
            ("sessions", "list", "--session-db", str(db)),
            ("sessions", "list", "--session-db=" + str(db)),
        )
        args = variants[placement % len(variants)]
        proc = fixture.run(*args)
        self.assertEqual(proc.returncode, 0, (args, proc.stderr))
        self.assertEqual(proc.stderr, b"", args)
        self.assertEqual(self.provider_state(fixture), before, "sessions list contacted provider")
        text = proc.stdout.decode("utf-8")
        rows = SESSION_ROW.findall(text)
        self.assertEqual(len(rows), 1, text)
        self.assertEqual(rows[0][0], "1", text)
        line = next((item for item in text.splitlines() if item.startswith("#1 ")), "")
        self.assertTrue(line, text)
        self.assertRegex(line, r"\bask\b")
        self.assertIn("chatgpt", line)
        return rows[0][1]

    def show_text(self, fixture, db, selector: str = "1", placement: int = 0):
        before = self.provider_state(fixture)
        variants = (
            ("sessions", "show", selector, "--session-db", str(db)),
            ("--session-db", str(db), "sessions", "show", selector),
            ("sessions", "--session-db", str(db), "show", selector),
            ("sessions", "show", selector, "--session-db=" + str(db)),
        )
        args = variants[placement % len(variants)]
        proc = fixture.run(*args)
        self.assertEqual(proc.returncode, 0, (args, proc.stderr))
        self.assertEqual(proc.stderr, b"", args)
        self.assertEqual(self.provider_state(fixture), before, "sessions show contacted provider")
        return proc.stdout.decode("utf-8")

    def assert_disabled(self, proc, explain: bool = False):
        self.assertGreater(proc.returncode, 0, (proc.returncode, proc.stderr))
        self.assertEqual(proc.stdout, b"")
        self.assertIn(b"session storage is disabled", proc.stderr.lower(), proc.stderr)
        if explain:
            self.assertTrue(
                b"--session-db" in proc.stderr or b"opt in" in proc.stderr.lower(),
                proc.stderr,
            )

    def assert_usage_error(self, proc, pattern: str):
        self.assertGreater(proc.returncode, 0, (proc.returncode, proc.stderr))
        self.assertEqual(proc.stdout, b"", proc.stdout)
        self.assertTrue(proc.stderr.strip(), "missing usage diagnostic")
        self.assertRegex(proc.stderr.decode("utf-8", "replace").lower(), pattern)

    def assert_ndjson_matches(self, base_stdout: bytes, saved_stdout: bytes):
        base_events = [json.loads(line) for line in base_stdout.splitlines()]
        saved_events = [json.loads(line) for line in saved_stdout.splitlines()]
        self.assertEqual(len(saved_events), len(base_events))
        self.assertEqual([event["type"] for event in saved_events],
                         [event["type"] for event in base_events])
        for base, saved in zip(base_events, saved_events):
            self.assertEqual(set(saved), set(base), (base, saved))
            if base["type"] == "session.started":
                self.assertEqual({k: v for k, v in saved.items() if k != "ts"},
                                 {k: v for k, v in base.items() if k != "ts"})
                self.assertIs(saved["resuming"], False)

    def test_placement_and_syntax_save_sessions(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 16
            root = fixture.root.resolve()
            fixture.env["HOME"] = str(root)
            initial = tree(root)
            baseline = self.ask_baseline(fixture)
            self.assertEqual(tree(root), initial, "ask without --session-db created files")
            self.assertEqual(baseline.stderr, b"", "unexpected baseline stderr")

            cases = [
                ("before split", root / "before-split.db",
                 ("--session-db", str(root / "before-split.db"), "ask", QUESTION)),
                ("before equals", root / "before-equals.db",
                 (f"--session-db={root / 'before-equals.db'}", "ask", QUESTION)),
                ("after split", root / "after-split.db",
                 ("ask", "--session-db", "after-split.db", QUESTION)),
                ("after equals", root / "after-equals.db",
                 ("ask", "--session-db=after-equals.db", QUESTION)),
                ("after prompt", root / "after-prompt.db",
                 ("ask", QUESTION, "--session-db", "after-prompt.db")),
                ("home path", root / "home-relative.db",
                 ("ask", "--session-db=~/home-relative.db", QUESTION)),
            ]
            for index, (label, db, args) in enumerate(cases):
                with self.subTest(case=label):
                    before_requests = len(fixture.requests)
                    proc = fixture.run(*args)
                    self.assertEqual(proc.returncode, 0, (label, proc.stderr))
                    self.assertEqual(proc.stdout, baseline.stdout, label)
                    self.assertEqual(proc.stderr, baseline.stderr, label)
                    self.assertEqual(len(fixture.requests), before_requests + 1, label)
                    self.assert_saved(db)
                    session_id = self.list_ids(fixture, db, placement=index)
                    self.assertNotIn(session_id.encode(), proc.stdout + proc.stderr,
                                     "ask announced its session id")

            expected = initial | {db.relative_to(root).as_posix() for _, db, _ in cases}
            self.assertEqual(tree(root), expected, "session flags created spurious files")

            json_base = fixture.run("ask", "--json", QUESTION)
            self.assertEqual(json_base.returncode, 0, json_base.stderr)
            json_db = root / "ask-json.db"
            json_saved = fixture.run("ask", "--json", "--session-db", str(json_db), QUESTION)
            self.assertEqual(json_saved.returncode, 0, json_saved.stderr)
            self.assertEqual(json_saved.stderr, json_base.stderr, "session save changed stderr")
            self.assert_saved(json_db)
            self.assert_ndjson_matches(json_base.stdout, json_saved.stdout)
            self.assertIn(REPLY.encode(), json_saved.stdout)
            session_id = self.list_ids(fixture, json_db, placement=1)
            self.assertNotIn(session_id.encode(), json_saved.stdout + json_saved.stderr)
            self.assertNotIn(str(json_db).encode(), json_saved.stdout + json_saved.stderr)
            self.assertEqual(tree(root), expected | {"ask-json.db"})

    def test_last_wins_and_no_session_false(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 40
            root = fixture.root.resolve()
            initial = tree(root)
            baseline = self.ask_baseline(fixture)
            self.assertEqual(tree(root), initial, "ask without opt-in created storage")
            self.assertEqual(baseline.stderr, b"")

            def enabled(label, args, db):
                before_requests = len(fixture.requests)
                proc = fixture.run(*args)
                self.assertEqual(proc.returncode, 0, (label, proc.stderr))
                self.assertEqual(proc.stdout, baseline.stdout, label)
                self.assertEqual(proc.stderr, baseline.stderr, label)
                self.assertEqual(len(fixture.requests), before_requests + 1, label)
                self.assert_saved(db)
                session_id = self.list_ids(fixture, db)
                self.assertNotIn(session_id.encode(), proc.stdout + proc.stderr)

            def disabled(label, args):
                before_files = tree(root)
                before_requests = len(fixture.requests)
                proc = fixture.run(*args)
                self.assertEqual(proc.returncode, 0, (label, proc.stderr))
                self.assertEqual(proc.stdout, baseline.stdout, label)
                self.assertEqual(proc.stderr, baseline.stderr, label)
                self.assertEqual(len(fixture.requests), before_requests + 1, label)
                self.assertEqual(tree(root), before_files, f"{label} created storage files")

            enabled_cases = [
                ("last split path wins",
                 ("ask", "--session-db", "first.db", "--session-db", "last.db", QUESTION),
                 root / "last.db", ("first.db",)),
                ("last equals value wins",
                 ("--session-db=first-before.db", "ask", "--session-db=second-before.db", QUESTION),
                 root / "second-before.db", ("first-before.db",)),
                ("no-session false after path",
                 ("ask", "--session-db", "ns-false.db", "--no-session=false", QUESTION),
                 root / "ns-false.db", ()),
                ("no-session false before command",
                 ("--no-session=false", "--session-db=ns-before.db", "ask", QUESTION),
                 root / "ns-before.db", ()),
                ("no-session toggled back to false",
                 ("ask", "--session-db", "ns-toggle.db", "--no-session", "--no-session=false", QUESTION),
                 root / "ns-toggle.db", ()),
                ("no-session zero false",
                 ("--no-session=1", "--no-session=0", "--session-db=ns-zero.db", "ask", QUESTION),
                 root / "ns-zero.db", ()),
                ("no-session Go spellings false",
                 ("ask", "--session-db", "ns-spell.db", "--no-session=TRUE", "--no-session=F", QUESTION),
                 root / "ns-spell.db", ()),
                ("no-session true then false split",
                 ("ask", "--no-session=true", "--no-session=false", "--session-db", "ns-split.db", QUESTION),
                 root / "ns-split.db", ()),
            ]
            for label, args, db, absent in enabled_cases:
                with self.subTest(case=label):
                    enabled(label, args, db)
                    for name in absent:
                        self.assertFalse(os.path.lexists(root / name), (label, name))

            disabled_cases = [
                ("veto after path",
                 ("ask", "--session-db", "veto-after.db", "--no-session", QUESTION)),
                ("veto before path",
                 ("ask", "--no-session", "--session-db", "veto-before-path.db", QUESTION)),
                ("veto last true",
                 ("ask", "--session-db", "veto-flip.db", "--no-session=false", "--no-session=true", QUESTION)),
                ("veto before command",
                 ("--no-session", "ask", "--session-db", "veto-prefix.db", QUESTION)),
                ("veto Go spellings true",
                 ("ask", "--session-db", "veto-spell.db", "--no-session=False", "--no-session=TRUE", QUESTION)),
                ("veto true then path",
                 ("ask", "--no-session=true", "--session-db", "veto-true-path.db", QUESTION)),
                ("blank equals final",
                 ("ask", "--session-db=blank-eq.db", "--session-db=", QUESTION)),
                ("blank split final",
                 ("ask", "--session-db", "blank-split.db", "--session-db", "", QUESTION)),
                ("blank whitespace final",
                 ("ask", "--session-db=blank-space.db", "--session-db", "   ", QUESTION)),
                ("blank before command",
                 ("--session-db=", "ask", QUESTION)),
                ("no-session false without path",
                 ("ask", "--no-session=false", QUESTION)),
            ]
            for label, args in disabled_cases:
                with self.subTest(case=label):
                    disabled(label, args)

            expected = initial | {
                db.relative_to(root).as_posix() for _, _, db, _ in enabled_cases
            }
            self.assertEqual(tree(root), expected, "unexpected storage files were created")

    def test_flag_looking_values_and_operands_are_preserved(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 30
            root = fixture.root.resolve()
            baseline = self.ask_baseline(fixture)
            self.assertEqual(baseline.stderr, b"")

            def next_request():
                return json.dumps(fixture.requests[-1], ensure_ascii=False)

            def run_completed(label, args):
                before_requests = len(fixture.requests)
                proc = fixture.run(*args)
                self.assertEqual(proc.returncode, 0, (label, proc.stderr, proc.stdout[-300:]))
                self.assertEqual(proc.stdout, baseline.stdout, label)
                self.assertEqual(proc.stderr, baseline.stderr, label)
                self.assertEqual(len(fixture.requests), before_requests + 1, label)
                return proc

            def run_without_storage(label, args, *needles):
                before_files = tree(root)
                proc = run_completed(label, args)
                self.assertEqual(tree(root), before_files, f"{label} created storage files")
                wire = next_request()
                for needle in needles:
                    self.assertIn(needle, wire, label)
                return proc

            path_cases = [
                ("split path --help", ("ask", "--session-db", "--help", QUESTION),
                 "--help", root / "--help", ()),
                ("split path --", ("ask", "--session-db", "--", QUESTION),
                 "--", root / "--", ()),
                ("split path --no-session", ("ask", "--session-db", "--no-session", QUESTION),
                 "--no-session", root / "--no-session", ()),
                ("split path --session-db=other",
                 ("ask", "--session-db", "--session-db=other.db", QUESTION),
                 "--session-db=other.db", root / "--session-db=other.db", ("other.db",)),
                ("equals path --no-session=false",
                 ("ask", "--session-db=--no-session=false", QUESTION),
                 "--no-session=false", root / "--no-session=false", ()),
            ]
            for index, (label, args, raw, db, absent) in enumerate(path_cases):
                with self.subTest(case=label):
                    proc = run_completed(label, args)
                    self.assert_saved(db)
                    session_id = self.list_ids(fixture, raw, placement=index)
                    self.assertNotIn(session_id.encode(), proc.stdout + proc.stderr)
                    for name in absent:
                        self.assertFalse(os.path.lexists(root / name), (label, name))

            attach = root / "--session-db"
            attach.write_text("ATTACH-ONE\n", encoding="utf-8")
            attach2 = root / "--session-db=attach.txt"
            attach2.write_text("ATTACH-THREE\n", encoding="utf-8")

            # A split value of a file or system-message flag is never a session flag.
            run_without_storage("--file value", ("ask", "--file", "--session-db", QUESTION),
                                "--session-db", "ATTACH-ONE", QUESTION)
            run_without_storage("-tf value", ("ask", "-tf", "--session-db", QUESTION),
                                "--session-db", "ATTACH-ONE", QUESTION)
            run_without_storage("-m value", ("ask", "-m", "--session-db", QUESTION),
                                "--session-db", QUESTION)
            run_without_storage("--system-message --help",
                                ("ask", "--system-message", "--help", QUESTION),
                                "--help", QUESTION)

            before_files = tree(root)
            proc = fixture.run("ask", "-ttf", "--session-db", "--session-db", "bundle.db", QUESTION)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, baseline.stdout)
            self.assertEqual(proc.stderr, baseline.stderr)
            wire = next_request()
            self.assertIn("ATTACH-ONE", wire)
            self.assertIn(QUESTION, wire)
            self.assert_saved(root / "bundle.db")
            self.assertEqual(tree(root) - before_files, {"bundle.db"})
            shown = self.show_text(fixture, root / "bundle.db")
            self.assertIn(f"user: {QUESTION}", shown)
            self.assertNotIn("ATTACH-ONE", shown)
            self.assertIn(f"assistant: {REPLY}", shown)

            before_files = tree(root)
            proc = fixture.run("ask", "-tf--session-db=attach.txt", "--session-db", "bundle2.db", QUESTION)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, baseline.stdout)
            self.assertEqual(proc.stderr, baseline.stderr)
            wire = next_request()
            self.assertIn("ATTACH-THREE", wire)
            self.assertIn(QUESTION, wire)
            self.assert_saved(root / "bundle2.db")
            self.assertEqual(tree(root) - before_files, {"bundle2.db"})
            shown = self.show_text(fixture, root / "bundle2.db", placement=1)
            self.assertIn(f"user: {QUESTION}", shown)
            self.assertNotIn("ATTACH-THREE", shown)

            run_without_storage(
                "operands after marker",
                ("ask", "--", "--session-db", "operand.db", "--no-session", "--help"),
                "--session-db operand.db --no-session --help",
            )
            self.assertFalse(os.path.lexists(root / "operand.db"))

            before_files = tree(root)
            proc = fixture.run(
                "ask", "--session-db", "marker.db", "--",
                "--no-session", "--session-db=operand2.db", "--help",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, baseline.stdout)
            self.assertEqual(proc.stderr, baseline.stderr)
            prompt = "--no-session --session-db=operand2.db --help"
            self.assertIn(prompt, next_request())
            self.assert_saved(root / "marker.db")
            self.assertEqual(tree(root) - before_files, {"marker.db"})
            self.assertFalse(os.path.lexists(root / "operand2.db"))
            shown = self.show_text(fixture, root / "marker.db", placement=2)
            self.assertIn(f"user: {prompt}", shown)
            self.assertIn(f"assistant: {REPLY}", shown)

    def test_missing_and_invalid_session_flags_are_usage_errors(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 4
            root = fixture.root
            broken = root / "broken.yaml"
            broken.write_text("exec:\n  suggestions: not-an-integer\n", encoding="utf-8")
            initial = tree(root)
            traffic = self.provider_state(fixture)

            control = fixture.run("--config", str(broken), "config", "show")
            self.assertGreater(control.returncode, 0, control.stdout)
            self.assertEqual(self.provider_state(fixture), traffic, "config show contacted provider")
            self.assertEqual(tree(root), initial, "config show created files")

            cases = [
                ("missing before command", ("--session-db",),
                 r"session-db|requires|needs|argument|value"),
                ("missing ask", ("ask", "--session-db"),
                 r"session-db|requires|needs|argument|value"),
                ("missing chat", ("chat", "--session-db"),
                 r"session-db|requires|needs|argument|value"),
                ("missing sessions", ("sessions", "--session-db"),
                 r"session-db|requires|needs|argument|value"),
                ("invalid bool ask", ("ask", "--no-session=maybe", QUESTION),
                 r"no-session|boolean|bool"),
                ("invalid bool empty chat", ("chat", "--no-session="),
                 r"no-session|boolean|bool"),
                ("invalid bool two sessions", ("sessions", "--no-session=2"),
                 r"no-session|boolean|bool"),
                ("invalid bool before command", ("--no-session=maybe", "ask", QUESTION),
                 r"no-session|boolean|bool"),
                ("invalid bool search", ("sessions", "--no-session=yes", "search", "alpha"),
                 r"no-session|boolean|bool"),
            ]
            for label, args, pattern in cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assert_usage_error(proc, pattern)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")

            broken_cases = [
                ("broken config missing", ("--config", str(broken), "ask", "--session-db"),
                 r"session-db|requires|needs|argument|value"),
                ("broken config bool chat", ("--config", str(broken), "chat", "--no-session=maybe"),
                 r"no-session|boolean|bool"),
                ("broken config bool sessions", ("--config", str(broken), "sessions", "--no-session=2"),
                 r"no-session|boolean|bool"),
            ]
            for label, args, pattern in broken_cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assert_usage_error(proc, pattern)
                    self.assertNotIn(str(broken).encode(), proc.stderr, "config path leaked")
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")

    def test_sessions_require_consent_and_read_missing_db_without_creating(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 2
            root = fixture.root
            broken = root / "broken.yaml"
            broken.write_text("exec:\n  suggestions: not-an-integer\n", encoding="utf-8")
            initial = tree(root)
            traffic = self.provider_state(fixture)

            control = fixture.run("--config", str(broken), "config", "show")
            self.assertGreater(control.returncode, 0, control.stdout)
            self.assertEqual(self.provider_state(fixture), traffic)
            self.assertEqual(tree(root), initial)

            disabled_cases = [
                ("default", ("sessions",), True),
                ("list", ("sessions", "list"), True),
                ("show", ("sessions", "show", "1"), True),
                ("search", ("sessions", "search", "alpha"), True),
                ("blank equals", ("sessions", "--session-db="), True),
                ("blank split", ("sessions", "--session-db", ""), True),
                ("blank whitespace", ("sessions", "--session-db=   "), True),
                ("no-session false no path", ("--no-session=false", "sessions"), True),
                ("no-session flag", ("sessions", "--no-session"), False),
                ("veto after path", ("sessions", "--session-db", "veto.db", "--no-session"), False),
                ("veto before path", ("--no-session", "sessions", "--session-db", "veto2.db"), False),
                ("veto final toggle",
                 ("sessions", "--no-session=false", "--no-session=true", "--session-db=veto3.db"),
                 False),
                ("broken config skipped", ("--config", str(broken), "sessions"), True),
            ]
            for label, args, explain in disabled_cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assert_disabled(proc, explain=explain)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")

            missing_cases = [
                ("list after split", ("sessions", "list", "--session-db", "missing.db"),
                 "No sessions found."),
                ("list before equals", ("--session-db=missing.db", "sessions", "list"),
                 "No sessions found."),
                ("default list", ("sessions", "--session-db=missing.db"), "No sessions found."),
                ("list no-session false",
                 ("sessions", "list", "--session-db", "missing.db", "--no-session=false"),
                 "No sessions found."),
                ("search", ("sessions", "search", "--session-db", "missing.db", "alpha"),
                 "No results found."),
                ("search marker",
                 ("sessions", "--session-db", "missing.db", "search", "--", "--limit"),
                 "No results found."),
            ]
            for label, args, expected in missing_cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assertEqual(proc.returncode, 0, (label, proc.stderr))
                    self.assertEqual(proc.stderr, b"", label)
                    self.assertIn(expected, proc.stdout.decode("utf-8"), label)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")

            show_cases = [
                ("show number", ("sessions", "--session-db", "missing.db", "show", "1")),
                ("show json", ("sessions", "--session-db", "missing.db", "show", "--json", "1")),
                ("show marker", ("sessions", "show", "--session-db", "missing.db", "--", "--help")),
            ]
            for label, args in show_cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assertGreater(proc.returncode, 0, (label, proc.stdout))
                    self.assertEqual(proc.stdout, b"", label)
                    self.assertIn(b"session not found", proc.stderr.lower(), label)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")
            self.assertFalse(os.path.lexists(root / "missing.db"))
            self.assert_no_sidecars(root / "missing.db")

    def test_sessions_flags_last_wins_and_validation(self):
        with GPT() as fixture:
            fixture.turns = [REPLY] * 2
            root = fixture.root.resolve()
            seed = root / "seed.db"
            proc = fixture.run("--session-db", seed, "ask", QUESTION)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assert_saved(seed)
            after_seed = tree(root)
            traffic = self.provider_state(fixture)

            session_id = self.list_ids(fixture, seed, placement=0)
            shown = self.show_text(fixture, seed, placement=0)
            self.assertIn(f"Session: {session_id}", shown)
            self.assertIn(f"user: {QUESTION}", shown)
            self.assertIn(f"assistant: {REPLY}", shown)
            self.assertIn("ask", shown)
            self.assertIn("chatgpt", shown)

            def list_ok(label, args, expect_row=True):
                before = self.provider_state(fixture)
                proc = fixture.run(*args)
                self.assertEqual(proc.returncode, 0, (label, proc.stderr))
                self.assertEqual(proc.stderr, b"", label)
                self.assertEqual(self.provider_state(fixture), before, label)
                text = proc.stdout.decode("utf-8")
                if expect_row:
                    rows = SESSION_ROW.findall(text)
                    self.assertEqual(len(rows), 1, (label, text))
                    self.assertIn("#1", text)
                    self.assertRegex(text, r"\bask\b")
                    self.assertIn("chatgpt", text)
                else:
                    self.assertEqual(text.strip(), "No sessions found.", (label, text))
                return proc

            list_ok("last path wins",
                    ("sessions", "list", "--session-db", "missing.db", "--session-db", "seed.db"))
            self.assertFalse(os.path.lexists(root / "missing.db"))
            list_ok("last equals before command",
                    ("--session-db=missing.db", "--session-db=seed.db", "sessions", "list"))
            self.assertFalse(os.path.lexists(root / "missing.db"))
            list_ok("no-session false",
                    ("sessions", "list", "--session-db", "seed.db", "--no-session=false"))
            list_ok("no-session toggled false",
                    ("sessions", "--no-session", "--no-session=false",
                     "list", "--session-db=seed.db"))
            list_ok("limit split",
                    ("sessions", "list", "--session-db", "seed.db", "--limit", "1",
                     "--provider", "chatgpt", "--mode", "ask"))
            list_ok("limit equals",
                    ("sessions", "list", "--session-db=seed.db", "--limit=100",
                     "--provider=chatgpt", "--mode=ask"))
            list_ok("filter provider miss",
                    ("sessions", "list", "--session-db", "seed.db", "--provider", "ollama"),
                    expect_row=False)
            list_ok("filter mode miss",
                    ("sessions", "list", "--session-db", "seed.db", "--mode=chat"),
                    expect_row=False)

            proc = fixture.run("sessions", "show", "--session-db", "seed.db", "--json=false", "1")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(proc.stdout.startswith(b"Session: "), proc.stdout)
            self.assertEqual(self.provider_state(fixture), traffic)

            proc = fixture.run("sessions", "search", "--session-db", "seed.db", "--", "--limit")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.decode("utf-8").strip(), "No results found.")

            proc = fixture.run("sessions", "--session-db", "seed.db", "show", "--", "--help")
            self.assertGreater(proc.returncode, 0, proc.stdout)
            self.assertEqual(proc.stdout, b"")
            self.assertIn(b"session not found", proc.stderr.lower())

            for label, args, explain in [
                ("veto after path",
                 ("sessions", "--session-db", "seed.db", "--no-session", "list"), False),
                ("veto before path",
                 ("--no-session", "sessions", "--session-db", "seed.db", "list"), False),
                ("veto final flip",
                 ("sessions", "--session-db=seed.db", "--no-session=false", "--no-session=TRUE", "list"),
                 False),
                ("blank final path",
                 ("sessions", "list", "--session-db", "seed.db", "--session-db="), True),
                ("blank whitespace final",
                 ("sessions", "list", "--session-db=seed.db", "--session-db", "   "), True),
                ("no path", ("sessions", "--no-session=false", "list"), True),
            ]:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    self.assert_disabled(proc, explain=explain)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), after_seed, f"{label} created files")

            errors = [
                ("limit missing",
                 ("sessions", "list", "--session-db", "seed.db", "--limit"), r"limit"),
                ("limit zero",
                 ("sessions", "list", "--session-db", "seed.db", "--limit", "0"), r"limit"),
                ("limit high",
                 ("sessions", "list", "--session-db", "seed.db", "--limit=101"), r"limit"),
                ("limit nonnumeric",
                 ("sessions", "list", "--session-db", "seed.db", "--limit", "abc"), r"limit"),
                ("limit help value",
                 ("sessions", "list", "--session-db", "seed.db", "--limit", "--help"), r"limit"),
                ("provider missing",
                 ("sessions", "list", "--session-db", "seed.db", "--provider"), r"provider"),
                ("mode missing",
                 ("sessions", "list", "--session-db", "seed.db", "--mode"), r"mode"),
                ("mode invalid",
                 ("sessions", "list", "--session-db", "seed.db", "--mode", "plan"), r"mode"),
                ("list json unsupported",
                 ("sessions", "list", "--session-db", "seed.db", "--json"), r"unsupported|session"),
                ("unknown option",
                 ("sessions", "--session-db", "seed.db", "--bogus"), r"unsupported|session"),
                ("list operand",
                 ("sessions", "list", "--session-db", "seed.db", "extra"), r"argument|session"),
                ("show missing selector",
                 ("sessions", "show", "--session-db", "seed.db"), r"selector|session"),
                ("show extra selector",
                 ("sessions", "show", "--session-db", "seed.db", "1", "2"), r"selector|session"),
                ("show bad json bool",
                 ("sessions", "show", "--session-db", "seed.db", "--json=maybe", "1"),
                 r"json|boolean|bool"),
                ("search missing query",
                 ("sessions", "search", "--session-db", "seed.db"), r"query|search|session"),
                ("search blank query",
                 ("sessions", "search", "--session-db", "seed.db", "   "), r"query|search|session"),
                ("delete unsupported",
                 ("sessions", "delete", "--session-db", "seed.db", "1"), r"argument|option|session"),
            ]
            for label, args, pattern in errors:
                with self.subTest(case=label):
                    before_files = tree(root)
                    proc = fixture.run(*args)
                    self.assert_usage_error(proc, pattern)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), before_files, f"{label} created files")

            self.assertEqual(tree(root), after_seed)
            self.assertEqual(self.provider_state(fixture), traffic)

    def test_chat_session_flags_are_accepted_before_terminal_check(self):
        with GPT() as fixture:
            root = fixture.root
            initial = tree(root)
            traffic = self.provider_state(fixture)
            cases = [
                ("after split", ("chat", "--session-db", "chat.db")),
                ("after equals", ("chat", "--session-db=chat.db")),
                ("before split", ("--session-db", "chat.db", "chat")),
                ("before equals", ("--session-db=chat.db", "chat")),
                ("no-session false",
                 ("chat", "--session-db", "chat.db", "--no-session=false")),
                ("toggle false",
                 ("--no-session", "--no-session=false", "--session-db=chat.db", "chat")),
                ("veto", ("chat", "--session-db", "chat.db", "--no-session")),
                ("blank path", ("chat", "--session-db=")),
                ("no opt-in", ("chat",)),
            ]
            for label, args in cases:
                with self.subTest(case=label):
                    proc = fixture.run(*args)
                    output = (proc.stdout + proc.stderr).decode("utf-8", "replace").lower()
                    self.assertGreater(proc.returncode, 0, (label, output))
                    self.assertRegex(output, r"terminal|tty|interactive", label)
                    self.assertNotIn("unknown chat option", output, label)
                    self.assertNotIn("session storage is disabled", output, label)
                    self.assertNotIn("usage:", output, label)
                    self.assertEqual(self.provider_state(fixture), traffic, label)
                    self.assertEqual(tree(root), initial, f"{label} created files")

    def test_help_advertises_opt_in_and_saved_scope(self):
        with GPT() as fixture:
            expected = {}
            for topic in ("ask", "chat", "sessions"):
                proc = fixture.run(topic, "--help")
                self.assertEqual(proc.returncode, 0, (topic, proc.stderr))
                self.assertEqual(proc.stderr, b"", topic)
                self.assertTrue(proc.stdout.endswith(b"\n"), topic)
                text = proc.stdout.decode("utf-8")
                self.assertFalse(text.endswith("\n\n"), topic)
                self.assertNotIn("\x1b", text, topic)
                for alias in (("help", topic), (topic, "-h")):
                    other = fixture.run(*alias)
                    self.assertEqual(other.returncode, 0, (alias, other.stderr))
                    self.assertEqual(other.stderr, b"", alias)
                    self.assertEqual(other.stdout, proc.stdout, alias)
                low = text.lower()
                self.assertIn("--session-db", text, topic)
                self.assertIn("--no-session", text, topic)
                self.assertRegex(
                    low,
                    r"opt[- ]?in|off unless|unless you|unless a|no default|requires --session-db"
                    r"|disabled by default|off by default",
                    topic,
                )
                self.assertRegex(low, r"completed|successful|finished", topic)
                self.assertRegex(low, r"save|saved|saves|stor|record", topic)
                self.assertRegex(low, r"dialogue|question|prompt", topic)
                self.assertIn("tool", low, topic)
                if topic != "sessions":
                    self.assertIn("--resume", text, topic)
                    for export_only in ("--include-system", "--include-reasoning",
                                        "--include-raw-reasoning", "--include-audio"):
                        self.assertNotIn(export_only, text, (topic, export_only))
                else:
                    self.assertNotIn("--resume", text, topic)
                for absent in (
                    "--visibility", "--yes", "--status", "--tag",
                    "--public", "--no-tools", "--no-images", "sessions.path",
                    "sessions.max_age", "sessions.max_count",
                ):
                    self.assertNotIn(absent, text, (topic, absent))
                expected[topic] = proc.stdout

            sessions_text = expected["sessions"].decode("utf-8")
            for token in ("list", "show", "search", "export"):
                self.assertIn(token, sessions_text, token)
            self.assertNotRegex(
                sessions_text.lower(),
                r"\b(?:delete|share|reset|browse|gist|untag)\b",
            )

            for command, tokens in {
                "list": ("--limit", "--provider", "--mode"),
                "show": ("--json",),
                "search": ("search",),
                "export": ("--include-system", "--include-reasoning",
                           "--include-raw-reasoning", "--include-audio"),
            }.items():
                proc = fixture.run("sessions", command, "--help")
                self.assertEqual(proc.returncode, 0, (command, proc.stderr))
                self.assertEqual(proc.stderr, b"", command)
                text = proc.stdout.decode("utf-8")
                self.assertIn("--session-db", text, command)
                self.assertIn("--no-session", text, command)
                for token in tokens:
                    self.assertIn(token, text, (command, token))

            root_proc = fixture.run("--help")
            self.assertEqual(root_proc.returncode, 0, root_proc.stderr)
            self.assertEqual(root_proc.stderr, b"")
            root_text = root_proc.stdout.decode("utf-8")
            self.assertIn("sessions", root_text)
            self.assertIn("--session-db", root_text)
            self.assertIn("--no-session", root_text)
            self.assertNotIn("--resume", root_text)
            invalid = [
                (("ask", "--resume=#1", "question"), b"session storage is disabled; cannot resume"),
                (("sessions", "export"), b"requires one nonblank selector"),
            ]
            invalid.extend(
                (("sessions", "export", flag + "=invalid", "#1"), b"invalid boolean")
                for flag in ("--include-system", "--include-reasoning",
                             "--include-raw-reasoning", "--include-audio")
            )
            for args, diagnostic in invalid:
                proc = fixture.run(*args)
                self.assertGreater(proc.returncode, 0, args)
                self.assertIn(diagnostic, proc.stderr, args)
            self.assertEqual(fixture.gets, 0, "help or invalid arguments contacted proxy discovery")
            self.assertEqual(fixture.requests, [], "help posted to provider")

    def test_help_skips_config_storage_and_provider(self):
        with GPT() as fixture:
            root = fixture.root
            broken = root / "broken.yaml"
            broken.write_text("exec:\n  suggestions: not-an-integer\n", encoding="utf-8")
            missing = root / "missing.yaml"
            initial = tree(root)
            traffic = self.provider_state(fixture)

            expected = {}
            for topic in ("ask", "chat", "sessions"):
                proc = fixture.run(topic, "--help")
                self.assertEqual(proc.returncode, 0, (topic, proc.stderr))
                self.assertEqual(proc.stderr, b"", topic)
                self.assertTrue(proc.stdout, topic)
                expected[topic] = proc.stdout
            root_help = fixture.run("--help")
            self.assertEqual(root_help.returncode, 0, root_help.stderr)
            self.assertEqual(root_help.stderr, b"")
            self.assertTrue(root_help.stdout)

            control = fixture.run("--config", str(broken), "config", "show")
            self.assertGreater(control.returncode, 0, control.stdout)
            self.assertEqual(self.provider_state(fixture), traffic, "config show contacted provider")
            self.assertEqual(tree(root), initial, "config show created files")

            help_db = root / "help.db"
            invocations = []
            for topic in ("ask", "chat", "sessions"):
                invocations.extend([
                    (topic, ("help", topic)),
                    (topic, (topic, "-h")),
                    (topic, ("--config", str(broken), topic, "--help")),
                    (topic, ("--config=" + str(missing), topic, "--help")),
                    (topic, ("--config", str(broken), "--session-db", str(help_db),
                             topic, "--help")),
                    (topic, (topic, "--session-db", str(help_db), "--help")),
                    (topic, ("--session-db", str(help_db), topic, "--help")),
                    (topic, (topic, "--session-db=" + str(help_db), "--help")),
                ])
            invocations.extend([
                ("root", ("--config", str(broken), "--help")),
                ("root", ("--config=" + str(missing), "--help")),
            ])
            for key, args in invocations:
                with self.subTest(args=args):
                    proc = fixture.run(*args)
                    want = root_help.stdout if key == "root" else expected[key]
                    self.assertEqual(proc.returncode, 0, (args, proc.stderr))
                    self.assertEqual(proc.stderr, b"", args)
                    self.assertEqual(proc.stdout, want, args)
                    self.assertEqual(self.provider_state(fixture), traffic, args)
                    self.assertEqual(tree(root), initial, f"{args} created files")

            sub = fixture.run("--config", str(broken), "sessions", "list", "--help")
            self.assertEqual(sub.returncode, 0, sub.stderr)
            self.assertEqual(sub.stderr, b"")
            self.assertIn(b"--limit", sub.stdout)
            self.assertEqual(self.provider_state(fixture), traffic)
            self.assertEqual(tree(root), initial)
            self.assertFalse(os.path.lexists(help_db), "help created a session database")

            saved_env = dict(fixture.env)
            try:
                for env_path in (broken, missing):
                    fixture.env["TERM_LLM_CONFIG"] = str(env_path)
                    env_control = fixture.run("config", "show")
                    self.assertGreater(env_control.returncode, 0, (env_path, env_control.stdout))
                    self.assertEqual(self.provider_state(fixture), traffic)
                    self.assertEqual(tree(root), initial)
                    for topic in ("ask", "chat", "sessions"):
                        for args in ((topic, "--help"), ("help", topic)):
                            proc = fixture.run(*args)
                            self.assertEqual(proc.returncode, 0, (args, proc.stderr))
                            self.assertEqual(proc.stderr, b"", args)
                            self.assertEqual(proc.stdout, expected[topic], args)
                            self.assertEqual(self.provider_state(fixture), traffic, args)
                            self.assertEqual(tree(root), initial, f"{args} created files")
                    proc = fixture.run("--help")
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stdout, root_help.stdout)
            finally:
                fixture.env = saved_env

            self.assertEqual(self.provider_state(fixture), traffic)
            self.assertEqual(tree(root), initial)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
