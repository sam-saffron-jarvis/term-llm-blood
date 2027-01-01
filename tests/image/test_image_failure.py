#!/usr/bin/env python3
"""Image proxy failures: python3 -B tests/image/test_image_failure.py ./term-llm."""

import base64
import json
import sys
import unittest

from image_driver import Image, PNG


PROVIDER_CANARY = b"synthetic-provider-body-canary"
FIXTURE_TOKEN = b"fake-test-only"
ORIGINAL_OUTPUT = b"existing destination must survive"


def image_reply(encoded):
    return json.dumps({"data": [{"b64_json": encoded}]}).encode("ascii")


class ImageFailure(unittest.TestCase):
    def assert_rejected(self, body, *, status=200):
        for mode in ("stdout", "new file", "existing file"):
            with self.subTest(output=mode), Image() as h:
                h.raw = body
                h.status = status
                output_dir = h.root / "failure-outputs"
                output_dir.mkdir()
                output = output_dir / "result.png"
                if mode == "existing file":
                    output.write_bytes(ORIGINAL_OUTPUT)

                # Exercise both normal and debug diagnostics for every failure.
                debug = () if mode == "stdout" else ("--debug",)
                result = h.run(
                    *debug, "--no-display", "--no-clipboard", "--no-spinner",
                    "-o", "-" if mode == "stdout" else str(output),
                    "Draw a circle",
                )

                self.assertEqual(len(h.posts), 1, "each failure must dispatch once")
                self.assertEqual(len(h.paths), 1, "each failure must send only one POST")
                self.assertGreater(result.returncode, 0, "expected a CLI error, not a signal")
                self.assertFalse(bool(result.stdout), "failure wrote to stdout")
                self.assertTrue(bool(result.stderr.strip()), "missing error diagnostic")
                self.assertFalse(b"Saved to:" in result.stderr, "failure reported a save")
                # Do not include untrusted diagnostic text in assertion output.
                diagnostics = result.stdout + result.stderr
                self.assertFalse(FIXTURE_TOKEN in diagnostics, "fixture credential leaked")
                self.assertFalse(PROVIDER_CANARY in diagnostics, "raw provider body leaked")
                if mode == "existing file":
                    self.assertEqual(list(output_dir.iterdir()), [output])
                    self.assertTrue(output.read_bytes() == ORIGINAL_OUTPUT,
                                    "failure changed the existing destination")
                else:
                    self.assertEqual(list(output_dir.iterdir()), [])

    def test_http_errors_are_redacted(self):
        message = (PROVIDER_CANARY + b" " + FIXTURE_TOKEN).decode("ascii")
        error = json.dumps({"error": {"message": message}}).encode("ascii")
        for status in (401, 429, 500):
            with self.subTest(status=status):
                self.assert_rejected(error, status=status)

    def test_http_error_cannot_publish_a_valid_image_body(self):
        encoded = base64.b64encode(PNG).decode("ascii")
        self.assert_rejected(image_reply(encoded), status=500)

    def test_malformed_payloads(self):
        # A complete image field does not make a truncated JSON document valid.
        valid = image_reply(base64.b64encode(PNG).decode("ascii"))
        for label, body in (
            ("truncated JSON", valid[:-1]),
            ("wrong data type", b'{"data":"' + PROVIDER_CANARY + b'"}'),
            ("invalid base64", image_reply("%" + PROVIDER_CANARY.decode("ascii"))),
        ):
            with self.subTest(reply=label):
                self.assert_rejected(body)

    def test_invalid_png(self):
        # Preserve the PNG signature to catch superficial format sniffing.
        bad_png = b"\x89PNG\r\n\x1a\n" + PROVIDER_CANARY
        self.assert_rejected(image_reply(base64.b64encode(bad_png).decode("ascii")))

    def test_empty_base64(self):
        self.assert_rejected(image_reply(""))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Leave argv[1] in place for the fixture until unittest has finished.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
