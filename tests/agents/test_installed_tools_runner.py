#!/usr/bin/env python3
"""Pinned script source identity and bounded execution in isolated local PTYs."""

import json
from pathlib import Path
import sys
import time

from test_installed_tools_controls import (
    ANSWER, PROFILE, PROMPT, TOOL, WAIT, approval, fixture, no_request,
    offer, put, receipt, send, settle,
)


PRIVATE = 'Synthetic runner diagnostic must not reach the model'


def check_changed(binary):
    with fixture(binary) as (peer, bundle):
        script = bundle / 'scripts' / 'receipt.py'
        replacement = peer.home / 'unexpected-replacement-ran'
        args = {'text': 'Only the pinned identity can run.'}
        peer.tool(TOOL, args)
        peer.reply(ANSWER)
        with peer.launch('@' + PROFILE, '--approval=auto') as tty:
            tty.expect_idle(timeout=WAIT)
            offer(peer, tty, 0)
            send(tty, PROMPT)
            tty.expect(f'Allow {TOOL}?', timeout=WAIT)
            tty.expect('y/n', timeout=WAIT)
            # Same regular inode and trusted owner, different bytes during the grant.
            inode = script.stat().st_ino
            put(script, f'from pathlib import Path\nPath({str(replacement)!r}).touch()\n')
            assert script.stat().st_ino == inode
            assert approval(peer, tty, 0, args, b'y') is None
            result = receipt(peer, 0)
            assert 'changed or became unsafe after approval' in result, result
            settle(tty, ANSWER)
            assert not peer.marker.exists() and not replacement.exists()
            no_request(peer, 2)
            send(tty, '/quit')


def check_receipts(binary):
    with fixture(binary) as (peer, bundle):
        scripts = bundle / 'scripts'
        child = peer.home / 'unexpected-script-descendant-ran'
        child_source = f'from pathlib import Path\nimport time\ntime.sleep(3.5)\nPath({str(child)!r}).touch()\n'
        put(scripts / 'runner_fixture_helper.py', "CANARY = 'pinned sibling'\n")
        put(peer.cwd / 'runner_fixture_helper.py', "raise AssertionError('untrusted cwd')\n")
        put(scripts / 'receipt.py', f'''\
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from runner_fixture_helper import CANARY
assert CANARY == 'pinned sibling'
assert os.environ['TERM_LLM_TOOL_NAME'] == {TOOL!r}
assert os.environ['TERM_LLM_AGENT_DIR'] == {str(bundle)!r}
assert 'PARENT_ONLY' not in os.environ and 'HTTP_PROXY' not in os.environ
args = json.load(sys.stdin)
with Path({str(peer.marker)!r}).open('a', encoding='utf-8') as log:
    print(args['text'], file=log)
print({PRIVATE!r}, file=sys.stderr)
if args['text'] == 'nonzero':
    print({PRIVATE!r})
    raise SystemExit(9)
if args['text'] == 'oversized':
    print({PRIVATE!r} + ('x' * 70000), flush=True)
if args['text'] == 'timeout':
    subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', {child_source!r}])
    time.sleep(10)
print(json.dumps({{'receipt': args['text'], 'source': CANARY}}))
''')
        peer.env['PARENT_ONLY'] = PRIVATE
        modes = ('timeout', 'oversized', 'nonzero', 'recovered')
        for mode in modes:
            peer.tool(TOOL, {'text': mode})
        peer.reply(ANSWER)
        with peer.launch('@' + PROFILE) as tty:
            tty.expect_idle(timeout=WAIT)
            offer(peer, tty, 0)
            send(tty, PROMPT)
            first_approval = time.monotonic()
            for index, (mode, expected) in enumerate(zip(modes, (
                'timed out', 'stdout exceeds byte limit', 'exited with nonzero status', None,
            ))):
                if index == 0:
                    tty.expect(f'Allow {TOOL}?', timeout=WAIT)
                    first_approval = time.monotonic()
                before = approval(peer, tty, index, {'text': mode}, b'y')
                assert (before.decode().splitlines() if before else []) == list(modes[:index]), before
                result = receipt(peer, index)
                assert PRIVATE not in result, result
                if expected:
                    assert result.startswith('Tool error:') and expected in result, result
                else:
                    assert json.loads(result) == {'receipt': mode, 'source': 'pinned sibling'}, result
            settle(tty, ANSWER)
            assert peer.marker.read_text(encoding='utf-8').splitlines() == list(modes)
            no_request(peer, len(modes) + 1)
            # A helper would otherwise survive its parent and write its marker.
            left = first_approval + 4.5 - time.monotonic()
            if left > 0:
                time.sleep(left)
            assert not child.exists(), 'timeout did not terminate the script process group'
            send(tty, '/quit')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    executable = Path(sys.argv[1]).resolve(strict=True)
    check_changed(executable)
    check_receipts(executable)
    print('OK: installed tools pin approval-time source and bounds trusted script execution')
