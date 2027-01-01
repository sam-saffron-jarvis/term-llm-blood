#!/usr/bin/env python3
"""Exercise terminal image output: python3 -B tests/image/test_image_kitty.py ./blood-term."""

import base64
import re
import sys
import unittest

from image_driver import Image, PNG


KITTY_ENV = {"TERM": "xterm-kitty", "TERM_PROGRAM": "", "KITTY_WINDOW_ID": ""}
GHOSTTY_ENV = {"TERM": "xterm-256color", "TERM_PROGRAM": "ghostty", "KITTY_WINDOW_ID": ""}
KITTY_PACKET = re.compile(rb"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\")
INLINE_GRAPHICS = re.compile(rb"\x1b(?:_G|\]1337;File=|P[0-9;]*q)")


class KittyImage(unittest.TestCase):
    def run_image(self, env, *flags):
        with Image() as h:
            result = h.run(
                "A synthetic test image", "-o", "preview.png", "--no-clipboard",
                "--no-spinner", *flags, env=env, tty=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((h.root / "preview.png").read_bytes(), PNG)
            return result

    def assert_direct_png(self, stdout):
        chunks = []
        more = False
        for header, payload in KITTY_PACKET.findall(stdout):
            if not payload:  # Ignore separate placement or cleanup commands.
                continue
            params = dict(field.split(b"=", 1) for field in header.split(b",") if field)
            if not chunks:
                self.assertIn(params.get(b"a", b"t"), (b"t", b"T"))
                self.assertEqual(params.get(b"t", b"d"), b"d", "upload must be inline")
                self.assertEqual(params.get(b"f"), b"100", "upload must be PNG")
            else:
                self.assertTrue(more, "unexpected upload after final Kitty packet")
            continuation = params.get(b"m", b"0")
            self.assertIn(continuation, (b"0", b"1"))
            more = continuation == b"1"
            chunks.append(payload)

        self.assertTrue(chunks, "missing Kitty upload on stdout")
        self.assertFalse(more, "unterminated Kitty upload")
        self.assertEqual(base64.b64decode(b"".join(chunks), validate=True), PNG)

    def test_kitty_and_ghostty_upload_the_original_png(self):
        for terminal, env in (("Kitty", KITTY_ENV), ("Ghostty", GHOSTTY_ENV)):
            with self.subTest(terminal=terminal):
                result = self.run_image(env)
                self.assert_direct_png(result.stdout)
                self.assertNotRegex(result.stderr, INLINE_GRAPHICS)

    def test_display_suppression_still_saves(self):
        for case, env, flags in (
            ("no-display", KITTY_ENV, ("--no-display",)),
            ("TERM=dumb", {**GHOSTTY_ENV, "TERM": "dumb"}, ()),
            ("CI", {**KITTY_ENV, "CI": "true"}, ()),
        ):
            with self.subTest(case=case):
                result = self.run_image(env, *flags)
                self.assertNotRegex(result.stdout, INLINE_GRAPHICS)
                self.assertNotRegex(result.stderr, INLINE_GRAPHICS)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
