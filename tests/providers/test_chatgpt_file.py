#!/usr/bin/env python3
"""ChatGPT ask file attachment tests through the existing Go proxy profile.

Usage: python3 -B tests/providers/test_chatgpt_file.py /path/to/blood-term
Only a temporary HOME, loopback fixture, and local synthetic files are used.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from chatgpt_driver import GPT


def input_text(body: dict) -> str:
    """Check the actual decoded content, including newlines, not JSON escapes."""
    return "\n".join(item["content"] for item in body["input"] if item.get("role") == "user")


def output_text(result) -> tuple[str, str]:
    return (
        result.stdout.decode("utf-8", "replace"),
        result.stderr.decode("utf-8", "replace"),
    )


class TestGPTAskFile(unittest.TestCase):
    def test_ask_attaches_file_text_to_chatgpt_input(self) -> None:
        with tempfile.TemporaryDirectory(prefix="blood-gpt-file-") as temp:
            path = Path(temp) / "note.txt"
            path.write_text(
                "ALPHA-731\nintended-file-body line\nOMEGA-118\n", encoding="utf-8"
            )
            with GPT() as g:
                result = g.run("ask", "-f", str(path), "Summarize the attached note.")
                stdout, stderr = output_text(result)
                self.assertEqual(
                    result.returncode,
                    0,
                    f"ask failed: stdout={stdout!r} stderr={stderr!r}",
                )
                self.assertIn("HELLO-GPT", stdout)
                self.assertEqual(len(g.requests), 1, "expected one ChatGPT POST")
                text = input_text(g.requests[0])
                for expected in (
                    f"<<<<< FILE: {path} >>>>>",
                    "ALPHA-731",
                    "intended-file-body line",
                    "OMEGA-118",
                    "<<<<< END FILE >>>>>",
                    "Summarize the attached note.",
                ):
                    self.assertIn(expected, text)

    def test_ask_sends_multiple_files_and_ranged_selection_in_order(self) -> None:
        with tempfile.TemporaryDirectory(prefix="blood-gpt-files-") as temp:
            first = Path(temp) / "first.txt"
            second = Path(temp) / "second.txt"
            first.write_text("drop-before\nkeep-one\nkeep-two\ndrop-after\n", encoding="utf-8")
            second.write_text("SECOND-FILE-MARKER body", encoding="utf-8")
            with GPT() as g:
                result = g.run(
                    "ask",
                    "--file",
                    f"{first}:2-3",
                    "-f",
                    str(second),
                    "Compare both attachments.",
                )
                stdout, stderr = output_text(result)
                self.assertEqual(
                    result.returncode,
                    0,
                    f"ask failed: stdout={stdout!r} stderr={stderr!r}",
                )
                self.assertIn("HELLO-GPT", stdout)
                self.assertEqual(len(g.requests), 1, "expected one ChatGPT POST")
                text = input_text(g.requests[0])
                first_label = f"<<<<< FILE: {first}:2-3 >>>>>"
                second_label = f"<<<<< FILE: {second} >>>>>"
                self.assertIn(first_label, text)
                self.assertIn("keep-one\nkeep-two", text)
                self.assertNotIn("drop-before", text)
                self.assertNotIn("drop-after", text)
                self.assertIn(second_label, text)
                self.assertIn("SECOND-FILE-MARKER body", text)
                self.assertIn("Compare both attachments.", text)
                self.assertLess(text.index(first_label), text.index(second_label))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
