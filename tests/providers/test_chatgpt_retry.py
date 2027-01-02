#!/usr/bin/env python3
"""A refused ChatGPT POST is resent as Go does, and only before any output:
python3 -B tests/providers/test_chatgpt_retry.py ./term-llm."""

import hashlib
import json
import signal
import subprocess
import sys
import time
import unittest

from chat_session_fixture import Terminal
from chatgpt_driver import GPT, PREFIX, sse_chunks
from test_tools_gpt import tool_turn


PROMPT = 'Synthetic retry probe'
ANSWER = 'HELLO-GPT'
CANARY = 'BLOOD-GPT-RETRY-CANARY'


def refused(status, headers=None, error=None):
    body = json.dumps({'error': dict(error or {}, message=CANARY)}).encode()

    def reply(handler, stop):
        handler.send_response(status)
        for key, value in (headers or {}).items():
            handler.send_header(key, value)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    return reply


def answered(handler, stop):
    handler.reply(200, sse_chunks(ANSWER), 'text/event-stream')


SOON = {'Retry-After-Ms': '100'}


class Retry(unittest.TestCase):
    def run_ask(self, turns, *args, timeout=20):
        with GPT() as g:
            g.turns = turns
            started = time.monotonic()
            result = g.run('ask', *args, PROMPT, timeout=timeout)
            self.elapsed = time.monotonic() - started
            self.posts = len(g.requests)
            self.bodies = g.requests
            output = result.stdout + result.stderr
            self.assertNotIn(g.token.encode(), output)
            self.assertNotIn(CANARY.encode(), output)
            return result

    def check_answer(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), ANSWER.encode())

    def check_failed(self, result, *messages):
        self.assertGreater(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, b'')
        for message in messages:
            self.assertIn(message.encode(), result.stderr)

    def test_rate_limit_then_success(self):
        result = self.run_ask([refused(429, SOON), answered])
        self.check_answer(result)
        self.assertEqual(self.posts, 2)
        self.assertEqual(self.bodies[0], self.bodies[1])
        self.assertIn(b'Retrying (1), waiting 0s...', result.stderr)

    def test_server_errors_back_off_without_a_server_delay(self):
        result = self.run_ask([refused(500), refused(503), answered])
        self.check_answer(result)
        self.assertEqual(self.posts, 3)
        self.assertIn(b'Retrying (2)', result.stderr)
        self.assertGreater(self.elapsed, 1.4)  # At least 0.5 s, then 1 s.

    def test_json_output_reports_the_retry(self):
        result = self.run_ask([refused(429, SOON), answered], '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        retry, = [e for e in events if e['type'] == 'retry']
        self.assertEqual((retry['attempt'], retry['max'], retry['wait_seconds']), (1, 0, 0.1))

    def test_authentication_is_retried_exactly_once(self):
        for status in (401, 403):
            with self.subTest(status=status):
                # The proxy refreshes its credential and accepts the resend.
                self.check_answer(self.run_ask([refused(status), answered]))
                self.assertEqual(self.posts, 2)
                result = self.run_ask([refused(status), refused(status), answered])
                self.check_failed(result, f'HTTP {status}', 'ChatGPT', 'delegated')
                self.assertEqual(self.posts, 2)

    def test_other_client_errors_are_not_retried(self):
        for status in (400, 404, 422):
            with self.subTest(status=status):
                self.check_failed(self.run_ask([refused(status), answered]), f'HTTP {status}')
                self.assertEqual(self.posts, 1)

    def test_usage_limit_beyond_the_window_reports_the_reset(self):
        headers = {'X-Codex-Primary-Used-Percent': '100', 'X-Codex-Secondary-Used-Percent': '40'}
        limit = {'type': 'usage_limit_reached', 'plan_type': 'plus', 'resets_in_seconds': 7200}
        result = self.run_ask([refused(429, headers, limit), answered])
        self.check_failed(result, 'ChatGPT usage limit reached (HTTP 429, plus plan)',
                          'Resets in 2 hours (usage: primary 100%, weekly 40%)',
                          'retry-after 2 hours exceeds the remaining retry window')
        self.assertEqual(self.posts, 1)

    def test_overload_is_named(self):
        result = self.run_ask([refused(529, {'Retry-After': '3600'}), answered])
        self.check_failed(result, 'ChatGPT is overloaded (HTTP 529)', 'retry-after 1 hours')
        self.assertEqual(self.posts, 1)

    def test_timeout_bounds_the_wait_between_attempts(self):
        result = self.run_ask([refused(429, {'Retry-After': '60'}), answered], '--timeout', '1s')
        self.check_failed(result, 'timeout')
        self.assertEqual(self.posts, 1)
        self.assertLess(self.elapsed, 4)

    def test_interrupt_ends_the_wait_without_resending(self):
        with GPT() as g:
            g.turns = [refused(429, {'Retry-After': '60'}), answered]
            process = subprocess.Popen([g.binary, 'ask', PROMPT], cwd=g.root, env=g.env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE)
            try:
                self.assertIn(b'Retrying (1), waiting 60s', process.stderr.readline())
                process.send_signal(signal.SIGINT)
                out, error = process.communicate(timeout=5)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            self.assertEqual(process.returncode, 0, error)
            self.assertEqual(out, b'')
            self.assertEqual(len(g.requests), 1)

    def test_chat_waits_and_shows_the_answer(self):
        with GPT() as g:
            g.turns = [refused(429, {'Retry-After-Ms': '1200'}), answered]
            env = {**g.env, 'NO_COLOR': '1', 'TERM_LLM_SKIP_UPDATE_CHECK': '1'}
            tty = Terminal(g.binary, [g.binary, 'chat', '--no-spinner'], env, g.root, rows=30, cols=120)
            try:
                tty.expect_idle()
                tty.send((PROMPT + '\r').encode())
                tty.expect('Retrying (1), waiting 1s')
                tty.expect(ANSWER)
                tty.expect_idle()
                self.assertNotIn('Retrying', tty.screen())
                tty.send(b'/quit\r')
                tty.finish()
            finally:
                tty.close()
            self.assertEqual(len(g.requests), 2)

    def test_request_and_discovery_identity(self):
        with GPT() as g:
            (g.root / 'probe.txt').write_text('probe\n', encoding='utf-8')
            g.turns = [tool_turn(json.dumps({'path': 'probe.txt'})), ANSWER]
            result = g.run('ask', '--tools', 'read_file', PROMPT)
            self.assertEqual(result.returncode, 0, result.stderr)
            root = f'http://127.0.0.1:{g.server.server_port}{PREFIX.rstrip("/")}'
            digest = hashlib.sha256(f'{root}\0{g.token}'.encode()).hexdigest()[:24]
            first, second = g.headers
            for headers in (first, second):
                self.assertEqual(headers['chatgpt-account-id'], 'proxy-' + digest)
                self.assertEqual(headers['originator'], 'term-llm')
                self.assertEqual(headers['user-agent'], 'term-llm/blood')
                self.assertEqual(headers['x-term-llm-proxy-app'], 'term-llm-blood')
                self.assertEqual(headers['accept'], 'text/event-stream')
                self.assertNotIn('x-term-llm-proxy-capabilities', headers)
                self.assertRegex(headers['session_id'], r'^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')
            # One command's tool rounds share a prompt-cache routing ID.
            self.assertEqual(first['session_id'], second['session_id'])
            discovery, = g.get_headers
            self.assertIn('on-refusal', discovery['x-term-llm-proxy-capabilities'].split(', '))
            self.assertNotIn('chatgpt-account-id', discovery)
            self.assertNotIn('session_id', discovery)

    def test_discovery_failure_names_the_provider_once(self):
        with GPT() as g:
            g.get_status = 401
            result = g.run('ask', PROMPT)
            self.assertGreater(result.returncode, 0)
            error = result.stderr.decode()
            self.assertIn('ChatGPT proxy discovery failed (HTTP 401)', error)
            self.assertNotIn('ChatGPT ChatGPT', error)
            self.assertNotIn('image', error.lower())
            self.assertNotIn(g.token, error)
            self.assertEqual(g.requests, [])


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
