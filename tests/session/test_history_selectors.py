#!/usr/bin/env python3
"""Session selector resolution across fresh processes: python3 -B tests/session/test_history_selectors.py ./term-llm.

Saves real ask turns through the synthetic loopback fixture, derives the session
IDs from `sessions list` and `show --json`, and checks exact ID, #number, plain
number, unique prefix, ambiguous shared prefix and literal misses containing
SQL wildcard characters. No transcript rows are injected and no random suffix
characters are guessed.
"""

import json
import re
import sys
import unittest

from chatgpt_driver import GPT


TURNS = (
    ("Remember the amber lantern.", "Amber lantern remembered."),
    ("Remember the cobalt compass.", "Cobalt compass remembered."),
    ("Remember the jade kettle.", "Jade kettle remembered."),
)
SESSION_ROW = re.compile(r"#([1-9][0-9]*)\b[^\n]*?\b([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b")
SESSION_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{16}")


def common_prefix(left, right):
    end = 0
    while end < min(len(left), len(right)) and left[end] == right[end]:
        end += 1
    return left[:end]


def unique_prefix(session_id, ids, numbers):
    """Return the shortest proper prefix of one real ID that no other ID shares."""
    for length in range(1, len(session_id)):
        candidate = session_id[:length]
        if candidate.isdigit() and int(candidate) in numbers:
            continue  # An exact positive number resolves by session number first.
        if sum(other.startswith(candidate) for other in ids) == 1:
            return candidate
    raise AssertionError(f"could not derive a unique prefix for {session_id}")


def ambiguous_prefix(ids, numbers):
    """Return a literal prefix shared by at least two real IDs."""
    best = ""
    for index, left in enumerate(ids):
        for right in ids[index + 1:]:
            shared = common_prefix(left, right)
            for length in range(len(shared), 0, -1):
                candidate = shared[:length]
                matching = [other for other in ids if other.startswith(candidate)]
                if len(matching) < 2 or any(len(other) <= len(candidate) for other in matching):
                    continue
                if candidate.isdigit() and int(candidate) in numbers:
                    continue  # That selector would resolve as a session number first.
                if len(candidate) > len(best):
                    best = candidate
                break
    if not best:
        raise AssertionError("could not derive an ambiguous prefix from saved IDs")
    return best


class SessionSelectors(unittest.TestCase):
    def test_show_resolves_selectors_and_rejects_ambiguous_or_wildcard_misses(self):
        with GPT() as fixture:
            fixture.env.update({
                f"XDG_{kind.upper()}_HOME": str(fixture.root / f".{kind}")
                for kind in ("data", "cache", "state")
            })
            fixture.turns = [reply for _, reply in TURNS]
            db = fixture.root / "selector-store.db"

            for prompt, reply in TURNS:
                saved = fixture.run("ask", "--session-db", db, prompt)
                self.assertEqual(saved.returncode, 0, saved.stderr)
                self.assertEqual(saved.stderr, b"")
                self.assertIn(reply.encode("utf-8"), saved.stdout)
            self.assertTrue(db.is_file(), "completed opt-in asks did not create the DB")
            self.assertEqual(len(fixture.requests), len(TURNS),
                             "expected exactly one completion per ask")

            provider_traffic = (fixture.gets, len(fixture.headers))

            def sessions(*args):
                result = fixture.run("--session-db", db, "sessions", *args)
                self.assertEqual((fixture.gets, len(fixture.headers)), provider_traffic,
                                 f"sessions {args!r} contacted the provider")
                return result

            def sessions_ok(*args):
                result = sessions(*args)
                self.assertEqual(result.returncode, 0, (args, result.stderr))
                self.assertEqual(result.stderr, b"", args)
                return result.stdout.decode("utf-8")

            listing = sessions_ok("list")
            rows = SESSION_ROW.findall(listing)
            self.assertEqual(len(rows), len(TURNS), listing)
            by_number = {}
            for number_text, session_id in rows:
                number = int(number_text)
                self.assertIsNotNone(SESSION_ID.fullmatch(session_id), session_id)
                self.assertNotIn(number, by_number, listing)
                by_number[number] = session_id
            self.assertEqual(set(by_number), set(range(1, len(TURNS) + 1)), listing)
            ids = list(by_number.values())
            self.assertEqual(len(set(ids)), len(ids), listing)
            numbers = set(by_number)

            # Derive the ID/number/content mapping from CLI JSON, not assumptions.
            metadata = {}
            for number, session_id in sorted(by_number.items()):
                detail = json.loads(sessions_ok("show", "--json", session_id))
                meta = detail["session"]
                self.assertEqual(meta["id"], session_id)
                self.assertEqual(meta["number"], number)
                self.assertEqual(meta["mode"], "ask")
                self.assertEqual(meta["provider"], "chatgpt")
                self.assertEqual(meta["status"], "complete")
                self.assertEqual(meta["user_turns"], 1)
                self.assertEqual(
                    [(m["role"], m["sequence"], m["turn_index"], m["parts"])
                     for m in detail["messages"]],
                    [("user", 0, 1, []), ("assistant", 1, 1, [])],
                )
                pair = (detail["messages"][0]["text_content"],
                        detail["messages"][1]["text_content"])
                self.assertIn(pair, TURNS)
                metadata[session_id] = (number, pair[0], pair[1])
            self.assertEqual(sorted(value[0] for value in metadata.values()),
                             list(range(1, len(TURNS) + 1)))

            prefixes = {session_id: unique_prefix(session_id, ids, numbers) for session_id in ids}
            shared = ambiguous_prefix(ids, numbers)
            shared_matches = [session_id for session_id in ids if session_id.startswith(shared)]
            self.assertGreaterEqual(len(shared_matches), 2, shared)
            self.assertTrue(all(len(session_id) > len(shared) for session_id in shared_matches))

            transcript = [text.encode("utf-8") for pair in TURNS for text in pair]
            for session_id in ids:
                number, prompt, reply = metadata[session_id]
                prefix = prefixes[session_id]
                self.assertTrue(session_id.startswith(prefix))
                self.assertEqual(sum(other.startswith(prefix) for other in ids), 1)

                # When session #2 exists, the plain number "2" is also a literal
                # prefix of every timestamped ID; exact positive number must win.
                selectors = (
                    ("exact ID", session_id),
                    ("#number", f"#{number}"),
                    ("plain number", str(number)),
                    ("unique prefix", prefix),
                )
                outputs = {}
                details = {}
                for label, selector in selectors:
                    with self.subTest(session=session_id, selector=label):
                        text = sessions_ok("show", selector)
                        lines = text.splitlines()
                        self.assertIn(f"Session: {session_id}", lines)
                        user_line = f"user: {prompt}"
                        assistant_line = f"assistant: {reply}"
                        self.assertIn(user_line, lines)
                        self.assertIn(assistant_line, lines)
                        self.assertLess(lines.index(user_line), lines.index(assistant_line))
                        outputs[label] = text

                        detail = json.loads(sessions_ok("show", "--json", selector))
                        self.assertEqual(detail["session"]["id"], session_id)
                        self.assertEqual(detail["session"]["number"], number)
                        self.assertEqual(detail["messages"][0]["text_content"], prompt)
                        self.assertEqual(detail["messages"][1]["text_content"], reply)
                        details[label] = detail
                self.assertEqual(len(set(outputs.values())), 1, outputs)
                self.assertEqual(
                    len({json.dumps(value, sort_keys=True) for value in details.values()}), 1
                )

            def assert_rejected(args, message, label):
                result = sessions(*args)
                self.assertNotEqual(result.returncode, 0, (label, result.stdout))
                self.assertGreater(result.returncode, 0, (label, result.stderr))
                self.assertEqual(result.stdout, b"", f"{label} emitted partial output")
                stderr = result.stderr.decode("utf-8")
                self.assertIn(message, stderr)
                self.assertLess(len(result.stderr), 4096)
                for text in transcript:
                    self.assertNotIn(text, result.stderr, f"{label} leaked transcript text")
                return result

            assert_rejected(("show", shared), "ambiguous session selector", "ambiguous text")
            assert_rejected(("show", "--json", shared), "ambiguous session selector",
                            "ambiguous JSON")

            sample = ids[0]
            misses = (
                "%",
                "_",
                f"{prefixes[sample]}%",
                f"{prefixes[sample]}_",
                f"{sample}%",
                f"{sample[:-1]}_",
                "no-such-session",
            )
            for selector in misses:
                with self.subTest(miss=selector):
                    assert_rejected(("show", selector), "session not found",
                                    f"literal miss {selector!r}")
            assert_rejected(("show", "--json", "%"), "session not found", "wildcard JSON miss")

            # Rejected selectors leave the same three rows in the same listing.
            self.assertEqual(SESSION_ROW.findall(sessions_ok("list")), rows)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
