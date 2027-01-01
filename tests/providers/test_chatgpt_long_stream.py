#!/usr/bin/env python3
"""A ChatGPT answer has no total deadline or raw size cap, only silence limits:
python3 -B tests/providers/test_chatgpt_long_stream.py ./term-llm."""

import json
import time
import unittest

from chatgpt_driver import GPT


PROMPT = 'Write a long synthetic answer.'
PARTIAL = 'PARTIAL-STREAM-TEXT'
IDLE_MS = 1500  # Shortens the five-minute silence limit; it cannot lengthen it.


def event(kind, **fields):
    return f'event: {kind}\ndata: {json.dumps(dict(type=kind, **fields))}\n\n'.encode()


def delta(text):
    return event('response.output_text.delta', delta=text)


COMPLETED = event('response.completed', response={
    'id': 'resp_long', 'status': 'completed', 'output': [],
    'usage': {'input_tokens': 2, 'output_tokens': 3, 'total_tokens': 5}})


def stream(*steps, kind='text/event-stream'):
    """A close-delimited 200 reply. A number pauses that many seconds."""
    def reply(handler, stop):
        handler.send_response(200)
        handler.send_header('Content-Type', kind)
        handler.end_headers()
        for step in steps:
            if isinstance(step, (int, float)):
                if stop.wait(step):
                    return
            else:
                handler.wfile.write(step)
                handler.wfile.flush()
    return reply


def silent_headers(handler, stop):
    stop.wait(4)


class LongStream(unittest.TestCase):
    def ask(self, turn, *args, idle=None, timeout=60):
        with GPT() as g:
            g.turns = [turn]
            if idle:
                g.env['TERM_LLM_TEST_STREAM_IDLE_MS'] = str(idle)
            started = time.monotonic()
            result = g.run('ask', *args, PROMPT, timeout=timeout)
            self.elapsed = time.monotonic() - started
            # Nothing here may send the request again: output may have started.
            self.assertEqual(len(g.requests), 1, result.stderr)
            self.assertNotIn(g.token.encode(), result.stdout + result.stderr)
            return result

    def check_failed(self, result, message):
        self.assertGreater(result.returncode, 0, result.stdout[-400:])
        self.assertIn(message, result.stderr)
        self.assertNotIn(PARTIAL.encode(), result.stderr)

    def test_raw_stream_beyond_eight_and_thirty_six_mebibytes(self):
        # Keepalive comments and ignored fields make the raw stream far larger
        # than the decoded answer, as long reasoning runs do.
        filler = b': keepalive ' + b'x' * 65000 + b'\n\n'
        padded = event('response.in_progress', response={'padding': 'y' * 65000})
        pieces = []
        for index in range(340):
            pieces += [delta(f'w{index} '), filler, padded]
        self.assertGreater(sum(map(len, pieces)), 40 * 1024 * 1024)
        result = self.ask(stream(*pieces, COMPLETED))
        self.assertEqual(result.returncode, 0, result.stderr[-600:])
        self.assertEqual(result.stdout.split(), [f'w{i}'.encode() for i in range(340)])

    def test_one_oversized_event_is_still_refused(self):
        result = self.ask(stream(delta('z' * (9 * 1024 * 1024)), COMPLETED))
        self.assertGreater(result.returncode, 0)
        self.assertEqual(result.stdout, b'')

    def test_json_body_stays_bounded(self):
        body = json.dumps({'status': 'completed', 'output': [], 'padding': 'p' * (9 * 1024 * 1024)})
        result = self.ask(stream(body.encode(), kind='application/json'))
        self.assertGreater(result.returncode, 0)
        self.assertEqual(result.stdout, b'')

    def test_slow_but_alive_stream_outlives_the_silence_limit(self):
        ping = b': ping\n\n'  # A few bytes a second is not a stall.
        steps = [step for _ in range(8) for step in (0.5, ping)]
        result = self.ask(stream(delta('HELLO'), *steps, delta(' GPT'), COMPLETED), idle=IDLE_MS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), b'HELLO GPT')
        self.assertGreater(self.elapsed, 2 * IDLE_MS / 1000)

    def test_silent_stream_fails_without_retry(self):
        result = self.ask(stream(delta(PARTIAL), 6, COMPLETED), idle=IDLE_MS)
        self.check_failed(result, b'ChatGPT stream stalled: nothing received')
        self.assertLess(self.elapsed, 5)

    def test_missing_response_headers_fail_without_retry(self):
        result = self.ask(silent_headers, idle=IDLE_MS)
        self.check_failed(result, b'ChatGPT sent no response headers')

    def test_explicit_timeout_stays_exact(self):
        steps = [step for _ in range(20) for step in (0.25, b': ping\n\n')]
        result = self.ask(stream(delta(PARTIAL), *steps, COMPLETED), '--timeout', '1500ms')
        self.assertGreater(result.returncode, 0)
        self.assertIn(b'timeout', result.stderr)
        self.assertLess(self.elapsed, 4)

    def test_stream_cut_after_output_is_not_replayed(self):
        result = self.ask(stream(delta(PARTIAL)))
        self.assertGreater(result.returncode, 0)
        self.assertEqual(result.stdout, b'')

    def test_overload_event_after_output_is_not_replayed(self):
        failed = event('response.failed', response={
            'status': 'failed', 'error': {'code': 'server_is_overloaded', 'message': PARTIAL}})
        result = self.ask(stream(delta(PARTIAL), failed))
        self.assertGreater(result.returncode, 0)
        self.assertEqual(result.stdout, b'')
        self.assertNotIn(PARTIAL.encode(), result.stderr)


if __name__ == '__main__':
    import sys
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
