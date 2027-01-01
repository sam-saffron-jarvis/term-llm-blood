#!/usr/bin/env python3
"""Swarm help and option-scanning checks: python3 -B tests/swarm/test_swarm_help.py ./term-llm.

Help must be independent of configuration, stdin and provider access. Literal
flag values and prompt operands after -- that look like help must not turn into
help, while valid help aliases must still succeed with an unusable config.
All provider-shaped traffic stays on the fixture's synthetic loopback server.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from swarm_fixture import SELECTOR, SwarmFixture


BINARY = None
TIMEOUT = 12


def _texts(node):
    """Yield every string value in a decoded JSON document."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _texts(value)


def _unexpected_reply(body, index):
    return 'MUST-NOT-CONTACT-PROVIDER'


def _ok_reply(body, index):
    return 'LOOPBACK-HELP-OK'


class SwarmHelpTests(unittest.TestCase):
    def _help_output(self, proc, label):
        self.assertEqual(
            proc.returncode, 0, f"{label}: rc={proc.returncode} stderr={proc.stderr!r}"
        )
        self.assertEqual(proc.stderr, b"", f"{label}: help wrote stderr={proc.stderr!r}")
        self.assertTrue(proc.stdout, f"{label}: help wrote no stdout")
        self.assertTrue(
            proc.stdout.endswith(b"\n"), f"{label}: help lacks trailing newline"
        )
        return proc.stdout

    def _run(self, fx, *args):
        try:
            return fx.run(*args, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {TIMEOUT}s")

    def _run_env(self, fx, env, *args):
        try:
            return subprocess.run(
                [fx.binary, *map(str, args)],
                cwd=fx.cwd,
                env=env,
                input=b'',
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {TIMEOUT}s")

    def _assert_no_loopback(self, fx):
        self.assertEqual(fx.gets, 0, 'help/invalid command discovered a provider')
        self.assertEqual(fx.posts, 0, 'help/invalid command posted to a provider')
        self.assertEqual(fx.requests, [], 'help/invalid command sent a model request')
        self.assertEqual(fx.headers, [], 'help/invalid command opened a request')
        self.assertEqual(fx.traffic, [], 'help/invalid command made loopback traffic')
        self.assertEqual(fx.active, 0)
        self.assertEqual(fx.peak, 0)

    def test_help_ignores_unusable_temp_config_in_all_forms(self):
        with SwarmFixture(BINARY, _unexpected_reply) as fx:
            with tempfile.TemporaryDirectory(prefix='n06-help-') as temp:
                temp = Path(temp)
                broken = temp / 'broken.yaml'
                broken.write_text(
                    'exec:\n  suggestions: not-an-integer\n', encoding='utf-8'
                )
                missing = temp / 'missing.yaml'

                root_help = self._help_output(self._run(fx, '--help'), '--help')
                self.assertEqual(
                    self._help_output(self._run(fx, '-h'), '-h'), root_help
                )
                self.assertEqual(
                    self._help_output(self._run(fx, 'help'), 'help'), root_help
                )
                swarm_help = self._help_output(
                    self._run(fx, 'swarm', '--help'), 'swarm --help'
                )
                self.assertEqual(
                    self._help_output(self._run(fx, 'swarm', '-h'), 'swarm -h'),
                    swarm_help,
                )
                self.assertEqual(
                    self._help_output(self._run(fx, 'help', 'swarm'), 'help swarm'),
                    swarm_help,
                )

                help_cases = (
                    ('root --help', ('--help',), root_help),
                    ('root -h', ('-h',), root_help),
                    ('root help', ('help',), root_help),
                    ('topic help swarm', ('help', 'swarm'), swarm_help),
                    ('direct swarm --help', ('swarm', '--help'), swarm_help),
                    ('direct swarm -h', ('swarm', '-h'), swarm_help),
                )
                explicit_prefixes = (
                    ('broken detached --config', ('--config', str(broken))),
                    ('broken attached --config', (f'--config={broken}',)),
                    ('missing attached --config', (f'--config={missing}',)),
                )
                for source, prefix in explicit_prefixes:
                    with self.subTest(source=source, control='config show'):
                        control = self._run(fx, *prefix, 'config', 'show')
                        self.assertNotEqual(
                            control.returncode,
                            0,
                            'unusable config unexpectedly loaded:\n'
                            f'{control.stdout.decode("utf-8", "replace")}',
                        )
                        self.assertTrue(control.stderr.strip(), control)
                    for label, args, expected in help_cases:
                        with self.subTest(source=source, case=label):
                            proc = self._run(fx, *prefix, *args)
                            self.assertEqual(
                                self._help_output(proc, f'{source} {label}'),
                                expected,
                                f'{source} {label} help depended on config',
                            )

                environ_cases = (
                    ('broken TERM_LLM_CONFIG', dict(fx.env, TERM_LLM_CONFIG=str(broken))),
                    ('missing TERM_LLM_CONFIG', dict(fx.env, TERM_LLM_CONFIG=str(missing))),
                )
                broken_xdg = temp / 'broken-xdg'
                discovered = broken_xdg / 'term-llm' / 'config.yaml'
                discovered.parent.mkdir(parents=True)
                discovered.write_text(
                    'exec:\n  suggestions: not-an-integer\n', encoding='utf-8'
                )
                discovery_env = {
                    key: value
                    for key, value in fx.env.items()
                    if key != 'TERM_LLM_CONFIG'
                }
                discovery_env['XDG_CONFIG_HOME'] = str(broken_xdg)
                environ_cases += (('broken discovered config', discovery_env),)
                for source, env in environ_cases:
                    with self.subTest(source=source, control='config show'):
                        control = self._run_env(fx, env, 'config', 'show')
                        self.assertNotEqual(
                            control.returncode,
                            0,
                            'unusable environment config unexpectedly loaded:\n'
                            f'{control.stdout.decode("utf-8", "replace")}',
                        )
                        self.assertTrue(control.stderr.strip(), control)
                    for label, args, expected in help_cases:
                        with self.subTest(source=source, case=label):
                            proc = self._run_env(fx, env, *args)
                            self.assertEqual(
                                self._help_output(proc, f'{source} {label}'),
                                expected,
                                f'{source} {label} help depended on config',
                            )

            self._assert_no_loopback(fx)

    def test_swarm_help_lists_supported_flags_and_safe_subset(self):
        with SwarmFixture(BINARY, _unexpected_reply) as fx:
            root = self._help_output(self._run(fx, '--help'), 'root --help')
            topic = self._help_output(
                self._run(fx, 'help', 'swarm'), 'help swarm'
            )
            direct = self._help_output(
                self._run(fx, 'swarm', '--help'), 'swarm --help'
            )
            short = self._help_output(self._run(fx, 'swarm', '-h'), 'swarm -h')

            self.assertEqual(topic, direct, 'help swarm differs from swarm --help')
            self.assertEqual(topic, short, 'swarm -h differs from swarm --help')
            self.assertNotEqual(root, topic, 'swarm help is not distinct from root')

            # Supported flags, including detached and attached values, must
            # not swallow an interspersed help request.
            for label, args in (
                ('swarm --json --help', ('swarm', '--json', '--help')),
                ('swarm --json=false --help', ('swarm', '--json=false', '--help')),
                ('swarm --count 3 --help', ('swarm', '--count', '3', '--help')),
                (
                    'swarm -p SELECTOR --help',
                    ('swarm', '-p', SELECTOR, '--help'),
                ),
                (
                    'swarm --provider=SELECTOR --help',
                    ('swarm', f'--provider={SELECTOR}', '--help'),
                ),
                (
                    'swarm --swarm-tools board_read --help',
                    ('swarm', '--swarm-tools', 'board_read', '--help'),
                ),
            ):
                with self.subTest(interspersed=label):
                    self.assertEqual(
                        self._help_output(self._run(fx, *args), label),
                        topic,
                        f'{label} did not render swarm help',
                    )

            self.assertIn(b'swarm', root.lower())
            self.assertIn(b'--config', root)

            flat = b' '.join(topic.split())
            lower = flat.lower()
            for token in (
                b'term-llm swarm',
                b'@agent',
                b'@developer',
                b'-p, --provider',
                b'--count',
                b'--concurrency',
                b'--max-turns',
                b'--json',
                b'--swarm-tools',
                b'-h, --help',
                b'--config',
                b'TERM_LLM_CONFIG',
                b'board_read',
                b'board_post',
                b'none',
                b'.js',
                b'export default',
            ):
                with self.subTest(token=token):
                    self.assertIn(token, topic, f'swarm help lacks {token!r}')
            for phrase in (
                b'chatgpt',
                b'--json[=bool]',
                b'1..128',
                b'--swarm-tools=none',
                b"--swarm-tools replaces the roster's tool selection",
                b'data only',
                b'literal export default',
                b'strict json',
                b'no javascript runs',
                b'custom tools are unsupported',
                b'same delegated chatgpt proxy',
                b'other providers are not supported',
                b'both are enabled when the roster omits tools',
                b"max-turns=0 uses the agent's positive limit or 50",
                b'--read-dir',
                b'--write-dir',
                b'--yolo',
                b'no session history',
                b'delegated tools are available',
            ):
                with self.subTest(phrase=phrase):
                    self.assertIn(phrase, lower, f'swarm help lacks {phrase!r}')

            # The private member entry point is an implementation detail and
            # must never be advertised as a command by any help surface.
            for label, text in (
                ('root --help', root),
                ('help swarm', topic),
                ('swarm --help', direct),
                ('swarm -h', short),
            ):
                with self.subTest(hidden=label):
                    self.assertNotIn(b'__swarm-member', text)
                    self.assertNotIn(b'__swarm', text)

            hidden = self._run(fx, 'help', '__swarm-member')
            self.assertNotEqual(hidden.returncode, 0)
            self.assertEqual(hidden.stdout, b'')
            self.assertTrue(hidden.stderr.strip(), hidden)

            self._assert_no_loopback(fx)

    def test_private_member_entry_rejects_direct_invocation(self):
        with SwarmFixture(BINARY, _unexpected_reply) as fx:
            proc = fx.run('__swarm-member', stdin=b'{"prompt":"untrusted direct stdin"}')
            self.assertEqual((proc.returncode, proc.stdout), (1, b''))
            self._assert_no_loopback(fx)

    def test_help_looking_detached_values_are_not_help(self):
        cases = (
            ('count --help', ('swarm', '--count', '--help', 'Review')),
            ('count -h', ('swarm', '--count', '-h', 'Review')),
            (
                'concurrency --help',
                ('swarm', '--concurrency', '--help', 'Review'),
            ),
            ('concurrency -h', ('swarm', '--concurrency', '-h', 'Review')),
            ('max-turns --help', ('swarm', '--max-turns', '--help', 'Review')),
            ('max-turns -h', ('swarm', '--max-turns', '-h', 'Review')),
            (
                'swarm-tools --help',
                ('swarm', '--swarm-tools', '--help', 'Review'),
            ),
            ('swarm-tools -h', ('swarm', '--swarm-tools', '-h', 'Review')),
            ('provider --help', ('swarm', '--provider', '--help', 'Review')),
            ('provider -h', ('swarm', '--provider', '-h', 'Review')),
            ('short provider --help', ('swarm', '-p', '--help', 'Review')),
            ('short provider -h', ('swarm', '-p', '-h', 'Review')),
        )
        with SwarmFixture(BINARY, _unexpected_reply) as fx:
            for label, args in cases:
                with self.subTest(case=label):
                    proc = self._run(fx, *args)
                    self.assertEqual(
                        proc.returncode,
                        1,
                        f'{label}: expected pre-admission error, got '
                        f'rc={proc.returncode} stdout={proc.stdout!r} '
                        f'stderr={proc.stderr!r}',
                    )
                    self.assertEqual(proc.stdout, b'', f'{label}: rendered help/receipt')
                    self.assertTrue(proc.stderr.strip(), f'{label}: missing diagnostic')
                    self.assertNotIn(b'Usage:', proc.stdout)
                    self.assertNotIn(b'term-llm swarm', proc.stdout)
            self._assert_no_loopback(fx)

    def test_help_looking_operand_after_double_dash_runs_via_loopback(self):
        cases = (
            ('bare --help operand', ('swarm', '--', '--help'), '--help'),
            ('boolean help disabled', ('swarm', '--help', '-h=false', 'Review'), 'Review'),
            ('last numeric and tool values win', (
                'swarm', '--count=0', '--count=1', '--concurrency=-1', '--concurrency=1',
                '--max-turns=-1', '--max-turns=1', '--swarm-tools=', '--swarm-tools=none',
                'Review',
            ), 'Review'),
            ('bare -h operand', ('swarm', '--', '-h'), '-h'),
            (
                'selector with --help operand',
                ('swarm', '@developer', '--', '--help'),
                '--help',
            ),
            (
                'flag with --help operand',
                ('swarm', '--count', '1', '--', '--help'),
                '--help',
            ),
        )
        expected_label = f'w01 @developer ({SELECTOR})'.encode()
        with SwarmFixture(BINARY, _ok_reply) as fx:
            for label, args, operand in cases:
                with self.subTest(case=label):
                    before_gets = fx.gets
                    before_posts = fx.posts
                    before_requests = len(fx.requests)
                    before_headers = len(fx.headers)
                    before_traffic = len(fx.traffic)

                    proc = self._run(fx, *args)
                    self.assertEqual(
                        proc.returncode,
                        0,
                        f'{label}: rc={proc.returncode} stderr={proc.stderr!r} '
                        f'stdout={proc.stdout!r}',
                    )
                    self.assertEqual(proc.stderr, b'', f'{label}: wrote stderr')
                    stdout = proc.stdout
                    self.assertNotIn(b'Usage:', stdout, f'{label}: rendered help')
                    self.assertNotIn(
                        b'term-llm swarm', stdout, f'{label}: rendered help'
                    )
                    self.assertIn(expected_label, stdout, f'{label}: missing receipt')
                    self.assertIn(
                        b'LOOPBACK-HELP-OK', stdout, f'{label}: missing loopback answer'
                    )
                    self.assertEqual(
                        stdout.count(b'LOOPBACK-HELP-OK'),
                        1,
                        f'{label}: expected one member receipt',
                    )

                    self.assertGreaterEqual(
                        fx.gets - before_gets, 1, f'{label}: no loopback discovery'
                    )
                    self.assertEqual(
                        fx.posts - before_posts,
                        1,
                        f'{label}: expected exactly one loopback POST',
                    )
                    self.assertEqual(
                        len(fx.requests) - before_requests,
                        1,
                        f'{label}: expected one recorded request',
                    )
                    self.assertEqual(
                        len(fx.headers) - before_headers,
                        1,
                        f'{label}: expected one request header set',
                    )
                    self.assertGreaterEqual(
                        len(fx.traffic) - before_traffic,
                        2,
                        f'{label}: expected discovery and response traffic only',
                    )
                    request = fx.requests[-1]
                    self.assertIn(
                        operand,
                        list(_texts(request)),
                        f'{label}: literal operand was not sent as the prompt',
                    )


if __name__ == '__main__':
    if len(sys.argv) < 2 or sys.argv[1].startswith('-'):
        sys.exit(f'Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]')
    BINARY = str(Path(sys.argv.pop(1)).resolve(strict=True))
    unittest.main()
