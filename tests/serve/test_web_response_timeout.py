#!/usr/bin/env python3
"""serve web --response-timeout: expire on stalled LLM, pause during approval, refresh per round."""

from pathlib import Path
import secrets
import subprocess
import sys
import time

from web_agent_fixture import Fixture, receipt, tool_call
from test_web_agent_controls import events, finish, json_request, start, text_of, until_prompt
from test_web_agent_approval_modes import serve_with_flags, stop_proc


def check_invalid_flags(binary):
    for bad in ('0s', '-5s', 'bogus'):
        proc = subprocess.run(
            [str(binary), 'serve', 'web', '--no-auth', '--response-timeout', bad],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
        )
        assert proc.returncode != 0, (bad, proc.returncode, proc.stderr)


def check_stalled_llm_times_out(binary, configured):
    """A limit from the flag, or from serve.response_timeout alone, ends a stalled turn."""
    def slow_peer(body, index):
        time.sleep(1.5)
        return 'too late'

    with Fixture(slow_peer, enabled=('read_file',)) as fx:
        flags = ['--yolo']
        if configured:
            text = fx.config.read_text(encoding='utf-8')
            fx.config.write_text(text.replace('serve:\n', 'serve:\n  response_timeout: 400ms\n', 1), encoding='utf-8')
        else:
            flags += ['--response-timeout', '400ms']
        proc, log_file, server = serve_with_flags(fx, binary, flags)
        try:
            started = time.monotonic()
            with start(server, 'Wait forever.', agent=fx.agent, token=fx.token) as (_, resp):
                done = finish(events(resp), 'response.failed')
            elapsed = time.monotonic() - started
            assert elapsed < 2.5, f'stalled LLM took too long to time out: {elapsed:.2f}s'
            terminal = done[-1]
            assert terminal['error']['type'] == 'timeout_error', terminal
            assert terminal['error']['message'].startswith(
                'Timed out because no LLM response completed within 400ms. Continue to resume'), terminal
        finally:
            stop_proc(proc, log_file)


def check_config_timeout_and_pause_during_approval(binary):
    # Configured serve.response_timeout is 600ms; wait 900ms while approval is pending.
    def peer(body, index):
        if index == 0:
            return tool_call('r1', 'read_file', {'path': 'observation.txt'})
        out = receipt(body['messages'], 'r1', 'read_file', {'path': 'observation.txt'})
        assert fx.read_value in out, out
        return 'Paused approval succeeded.'

    extra_cfg = 'serve:\n  response_timeout: 600ms\n'
    with Fixture(peer, enabled=('read_file',), config_extra=extra_cfg) as fx:
        # Remove duplicate serve: block by injecting response_timeout into the existing serve: section.
        text = fx.config.read_text(encoding='utf-8').replace('\n' + extra_cfg, '\n')
        text = text.replace('serve:\n', 'serve:\n  response_timeout: 600ms\n', 1)
        fx.config.write_text(text, encoding='utf-8')
        proc, log_file, server = serve_with_flags(fx, binary, ['--approval', 'prompt'])
        try:
            with start(server, 'Read after a slow human approval.', agent=fx.agent, token=fx.token) as (_, resp):
                sid = resp.headers['X-Session-ID']
                rid = resp.headers['X-Response-ID']
                stream = events(resp)
                prompt = until_prompt(stream)
                # Sleep longer than the 600ms response timeout while waiting for human approval.
                time.sleep(0.9)
                choices = {item['choice']: item['index'] for item in prompt['options']}
                res = json_request(server, 'POST', f'/v1/sessions/{sid}/approval', sid=sid, token=fx.token, payload={
                    'approval_id': prompt['approval_id'],
                    'response_id': rid,
                    'choice': choices['once'],
                    'resume_auto': False,
                })
                assert res['status'] == 'ok', res
                done = finish(stream, 'response.completed')
            assert text_of(done) == 'Paused approval succeeded.'
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


def check_refresh_per_llm_round(binary):
    # 3 rounds * 300ms each = 900ms > 600ms timeout, each round < 600ms.
    def peer(body, index):
        time.sleep(0.3)
        if index < 2:
            return tool_call(f'r{index}', 'read_file', {'path': 'observation.txt'})
        return 'Refreshed across rounds.'

    with Fixture(peer, enabled=('read_file',)) as fx:
        proc, log_file, server = serve_with_flags(fx, binary, ['--yolo', '--response-timeout', '600ms'])
        try:
            with start(server, 'Multi-round turn.', agent=fx.agent, token=fx.token) as (_, resp):
                done = finish(events(resp), 'response.completed')
            assert text_of(done) == 'Refreshed across rounds.'
            assert fx.posts == 3
        finally:
            stop_proc(proc, log_file)
        fx.assert_clean()


if __name__ == '__main__':
    bin_path = Path(sys.argv[1])
    check_invalid_flags(bin_path)
    check_stalled_llm_times_out(bin_path, configured=False)
    check_stalled_llm_times_out(bin_path, configured=True)
    check_config_timeout_and_pause_during_approval(bin_path)
    check_refresh_per_llm_round(bin_path)
    print('OK: serve web --response-timeout expires stalls, pauses during approval, and refreshes per LLM round')
