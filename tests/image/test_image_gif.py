#!/usr/bin/env python3
"""Animated image CLI contract: python3 -B tests/image/test_image_gif.py BINARY."""

import sys
import unittest

from image_driver import GIF, PNG, Image


PROMPT = "Animate a blinking dot"
OUTPUT = "custom animation.gif"
GENERATION_PATH = "/fixture/chatgpt/images/generations"


class ImageGIFTests(unittest.TestCase):
    def assert_generation(self, h):
        self.assertEqual(h.paths, [GENERATION_PATH])
        self.assertEqual(len(h.posts), 1)
        payload = h.posts[0]
        self.assertEqual(payload["prompt"], PROMPT)
        self.assertEqual(payload["output_format"], "gif")
        self.assertEqual(payload["size"], "auto")
        self.assertNotIn("gif", payload)
        return payload

    def assert_rejected(self, result):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.strip(), "missing error diagnostic")

    def test_save_animation_with_explicit_timing(self):
        with Image() as h:
            h.data = GIF
            result = h.run("--gif", "--frame-count", "2", PROMPT,
                           "--frame-duration-ms", "200", "-o", OUTPUT,
                           "--no-clipboard")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = self.assert_generation(h)
            self.assertEqual(payload["frame_count"], 2)
            self.assertEqual(payload["frame_duration_ms"], 200)
            self.assertEqual((h.root / OUTPUT).read_bytes(), GIF)
            self.assertIn(b"Saved to:", result.stderr)

    def test_raw_animation_omits_unspecified_timing(self):
        with Image() as h:
            h.data = GIF
            result = h.run(PROMPT, "--gif", "-o", "-", "--no-clipboard")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = self.assert_generation(h)
            self.assertNotIn("frame_count", payload)
            self.assertNotIn("frame_duration_ms", payload)
            self.assertEqual(result.stdout, GIF)

    def test_invalid_options_do_not_dispatch(self):
        cases = (
            ("--gif", "-i", "input.png"),
            ("--gif", "--frame-count", "1"),
            ("--gif", "--frame-count", "17"),
            ("--gif", "--frame-duration-ms", "19"),
            ("--gif", "--frame-duration-ms", "2001"),
            ("--frame-count", "2"),
            ("--frame-duration-ms", "200"),
            ("--gif", "--aspect-ratio", "1:1"),
            ("--gif", "-o", "animation.png"),
            ("-o", OUTPUT),
        )
        for args in cases:
            with self.subTest(args=args), Image() as h:
                if "-i" in args:
                    (h.root / "input.png").write_bytes(PNG)
                h.data = GIF if "--gif" in args else PNG
                result = h.run(PROMPT, *args, "--no-clipboard")
                self.assert_rejected(result)
                self.assertEqual(h.posts, [])
                self.assertEqual(h.paths, [])
                self.assertFalse((h.root / OUTPUT).exists())
                self.assertFalse((h.root / "animation.png").exists())

    def test_still_response_is_not_saved_as_gif(self):
        with Image() as h:
            h.data = PNG
            result = h.run(PROMPT, "--gif", "-o", OUTPUT, "--no-clipboard")
            self.assert_rejected(result)
            self.assert_generation(h)
            self.assertFalse((h.root / OUTPUT).exists())


if __name__ == "__main__":
    # Image reads the binary from sys.argv[1]; do not pass it to unittest.
    unittest.main(argv=[sys.argv[0]])
