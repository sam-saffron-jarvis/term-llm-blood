import sys
import unittest

from web_fixture import cli


class PlatformTests(unittest.TestCase):
    def assert_rejected(self, *args, secret=None):
        result = cli(BINARY, "serve", *args)
        self.assertNotEqual(result.returncode, 0)
        if secret is not None:
            self.assertFalse(secret in result.stdout or secret in result.stderr,
                             "serve echoed the supplied token")

    def test_invalid_platforms(self):
        for args in [("invalid-platform",), ("--platform", "invalid-platform"),
                     ("--platform=invalid-platform",)]:
            with self.subTest(args=args):
                self.assert_rejected(*args)

    def test_unsupported_options_do_not_echo_token(self):
        secret = "a17-test-token-never-echo"
        for token_args in [("--token", secret), (f"--token={secret}",)]:
            self.assert_rejected("web", *token_args, "--search", secret=secret)


if __name__ == "__main__":
    BINARY = sys.argv.pop(1)
    unittest.main()
