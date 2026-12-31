import sys
import unittest

from web_fixture import cli


class HostValidationTests(unittest.TestCase):
    def test_cli_rejects_every_host_except_literal_ipv4_loopback(self):
        for host in (
            "0.0.0.0",
            "192.0.2.1",
            "::",
            "::1",
            "::ffff:127.0.0.1",
            "127.0.0.2",
            "127.1",
            "localhost",
            "127.0.0.1 ",
            "",
        ):
            for args in (("--host", host), (f"--host={host}",)):
                with self.subTest(args=args):
                    result = cli(BINARY, "serve", "web", "--no-auth", *args)
                    self.assertGreater(result.returncode, 0)


if __name__ == "__main__":
    BINARY = sys.argv.pop(1)
    unittest.main()
