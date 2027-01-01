#!/usr/bin/env python3
"""Fail-closed profile tool controls using only synthetic profiles, a PTY and loopback inference."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from chat_session_fixture import OfflineChat
from test_profile_scope_controls import config, tools
from profile_tools_fixture import (AGENT, INSPECT_ARGS, INSPECT_RECEIPT, LOCAL_TOOLS, MEMORY_TOOLS,
                         RECALL_ARGS, RECALL_RECEIPT, STARTUP_PROMPT, install)


PROMPT = 'Exercise the synthetic authority controls.'
DONE = 'Profile control turn finished.'
SENTINEL = 'private-control-sentinel'
WAIT = 5


@contextmanager
def fixture(binary, **profile):
    with tempfile.TemporaryDirectory(prefix='controls-') as directory:
        root = Path(directory)
        with OfflineChat(binary, root, rows=32, cols=180) as peer:
            yield peer, install(peer, root, **profile)


@contextmanager
def launched(peer, *args):
    with peer.launch(*args) as tty:
        chunks = []
        feed = tty.frame.feed

        def record(chunk):
            chunks.append(chunk)
            feed(chunk)

        tty.frame.feed = record
        yield tty, chunks


def start(tty, answer=None):
    if answer is not None:
        tty.expect(STARTUP_PROMPT, timeout=WAIT)
        tty.send(answer)
    tty.expect_idle(timeout=WAIT)


def prompt(tty):
    tty.send((PROMPT + '\r').encode())


def finish(tty):
    tty.expect(DONE, timeout=WAIT)
    tty.send(b'/quit\r')


def expect_tools(peer, index, expected):
    assert tools(peer.wait_request(index, timeout=WAIT)) == set(expected), peer.requests[index]


def expect_approval(peer, tty, index, name, args):
    tty.expect(f'Allow {name}?', timeout=WAIT)
    tty.expect('y/n', timeout=WAIT)
    screen = tty.screen()
    assert 'Arguments:' in screen, screen
    encodings = (json.dumps(args, separators=(',', ':')), json.dumps(args))
    assert any(encoded in screen for encoded in encodings), (args, screen)
    with peer.cv:
        assert not peer.cv.wait_for(lambda: len(peer.requests) > index + 1, timeout=.12), screen


def receipt(peer, index):
    result = peer.wait_request(index + 1, timeout=WAIT)['messages'][-1]
    assert result['role'] == 'tool' and result['tool_call_id'] == f'call-{index}', result
    return result['content']


def check_decline_and_explicit(binary):
    with fixture(binary, enabled=LOCAL_TOOLS) as (peer, _):
        agent = '@' + AGENT
        # Enter and Esc are default-no, and bracketed paste must not accept y.
        for answer in (b'n', b'\r', b'\x1b', b'\x1b[200~y\x1b[201~'):
            index = len(peer.requests)
            peer.reply(DONE)
            with peer.launch(agent) as tty:
                tty.expect(STARTUP_PROMPT, timeout=WAIT)
                assert len(peer.requests) == index, peer.requests[index:]
                tty.send(answer)
                tty.expect_idle(timeout=WAIT)
                prompt(tty)
                finish(tty)
            expect_tools(peer, index, ())
            assert len(peer.requests) == index + 1

        # Recognizing the declaration cannot augment a literal CLI selection.
        # Plain chat does not inherit a preceding named profile's authority.
        for args, expected in (
            (('--no-search',), ()),
            ((agent, '--tools=none'), ()),
            ((agent, '--tools=read_file'), ('read_file', 'manage_workspace')),
        ):
            index = len(peer.requests)
            peer.reply(DONE)
            with launched(peer, *args) as (tty, chunks):
                start(tty)
                prompt(tty)
                finish(tty)
            assert STARTUP_PROMPT not in ''.join(chunks), (args, chunks)
            expect_tools(peer, index, expected)
            assert len(peer.requests) == index + 1

        # all preserves its old profile-filtered roster (including at least the
        # six explicitly listed native locals), never a memory script grant.
        index = len(peer.requests)
        peer.reply(DONE)
        with launched(peer, agent, '--tools=all', '--approval=prompt') as (tty, chunks):
            start(tty)
            prompt(tty)
            finish(tty)
        explicit = tools(peer.requests[index])
        assert set(LOCAL_TOOLS) <= explicit and not explicit & (set(MEMORY_TOOLS) | {'memory_write'}), explicit
        assert STARTUP_PROMPT not in ''.join(chunks), chunks
        assert len(peer.requests) == index + 1

        result = subprocess.run([str(peer.binary), 'chat', agent, '--prompt', PROMPT],
                                cwd=peer.cwd, env=peer.env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=WAIT)
        assert result.returncode == 1 and STARTUP_PROMPT not in result.stdout + result.stderr, result
        assert len(peer.requests) == index + 1, peer.requests[index + 1:]


def check_old_profile(binary):
    with fixture(binary, old=True) as (peer, _):
        peer.reply(DONE)
        with launched(peer, '@' + AGENT) as (tty, chunks):
            start(tty)
            prompt(tty)
            finish(tty)
        assert STARTUP_PROMPT not in ''.join(chunks), chunks
        expect_tools(peer, 0, ())
        assert len(peer.requests) == 1


def check_preference_ceiling(binary):
    # The installed shape separates built-in tool selection from tools.custom.
    # Preferences still narrow both, and cannot add a missing built-in.
    with fixture(binary, enabled=('read_file', 'shell')) as (peer, _):
        config(peer, f'\nagents:\n  preferences:\n    {AGENT}:\n'
                     '      tools_enabled: [read_file, grep, memory_recall]\n')
        peer.reply(DONE)
        with peer.launch('@' + AGENT) as tty:
            start(tty, b'y')
            prompt(tty)
            finish(tty)
        expect_tools(peer, 0, {'read_file', 'memory_recall'})
        # An affirmative session is never remembered for a fresh chat.
        peer.reply(DONE)
        with peer.launch('@' + AGENT) as tty:
            start(tty, b'\r')
            prompt(tty)
            finish(tty)
        expect_tools(peer, 1, ())
        assert len(peer.requests) == 2


def check_workspace_controls(binary):
    # Both the manifest's disabled list and preferences remain ceilings.
    with fixture(binary, disabled=('edit_file',)) as (peer, _):
        config(peer, f'\nagents:\n  preferences:\n    {AGENT}:\n'
                     '      tools_disabled: [memory_inspect, grep]\n')
        expected = {'read_file', 'glob', 'write_file', 'shell', 'memory_recall'}
        shell_target = peer.cwd / 'denied-shell.txt'
        write_target = peer.cwd / 'denied-write.txt'
        outside = peer.cwd.parent / 'outside-workspace.txt'
        shell = {'command': f'printf %s {SENTINEL} > {shell_target.name}'}
        write = {'path': write_target.name, 'content': SENTINEL}
        out_of_scope = {'path': str(outside), 'content': SENTINEL}
        for name, args in [('shell', shell), ('write_file', write), ('write_file', out_of_scope)]:
            peer.tool(name, args)
        peer.reply(DONE)
        # Use configured prompt mode; profile shell.auto_run must not override it.
        with peer.launch('@' + AGENT) as tty:
            start(tty, b'y')
            prompt(tty)
            for index, name, args, target, answer in (
                (0, 'shell', shell, shell_target, b'n'),
                (1, 'write_file', write, write_target, b'n'),
                (2, 'write_file', out_of_scope, outside, b'y'),
            ):
                expect_tools(peer, index, expected)
                expect_approval(peer, tty, index, name, args)
                assert not target.exists(), target
                tty.send(answer)
                content = receipt(peer, index).lower()
                if name == 'shell':
                    # Go includes the exact (unexecuted) command in this error.
                    assert content == 'error [permission_denied]: command not allowed: ' + shell['command'][:47].lower() + '...', content
                elif answer == b'n':
                    assert content == 'error [permission_denied]: access denied: ' + write_target.name, content
                else:
                    assert 'outside the permitted workspace scope' in content, content
                assert not target.exists(), (content, target)
                if name != 'shell':
                    assert SENTINEL not in content, content
            finish(tty)
        assert len(peer.requests) == 4 and not any(p.exists() for p in (shell_target, write_target, outside))


def check_memory_controls(binary):
    with fixture(binary) as (peer, _):
        invalid = (
            ('memory_recall', {'queries': ['x']}),
            ('memory_recall', {**RECALL_ARGS, 'command': SENTINEL}),
            ('memory_inspect', {'path': f'fragments/../{SENTINEL}.md'}),
            ('memory_inspect', {'path': 'fragments/exhibits/room/../beacon.md'}),
            ('memory_inspect', {'path': 'fragments/exhibits//beacon.md'}),
        )
        for name, args in (*invalid, ('memory_recall', RECALL_ARGS), ('memory_inspect', INSPECT_ARGS)):
            peer.tool(name, args)
        peer.reply(DONE)
        with launched(peer, '@' + AGENT, '--approval=prompt') as (tty, chunks):
            start(tty, b'y')
            prompt(tty)
            for index, _ in enumerate(invalid):
                content = receipt(peer, index)
                assert 'invalid memory tool arguments' in content.lower() and SENTINEL not in content, content
            for index, name, args, marker in (
                (len(invalid), 'memory_recall', RECALL_ARGS, peer.home / RECALL_RECEIPT),
                (len(invalid)+1, 'memory_inspect', INSPECT_ARGS, peer.home / INSPECT_RECEIPT),
            ):
                expect_approval(peer, tty, index, name, args)
                assert not marker.exists(), marker
                tty.send(b'n')
                content = receipt(peer, index)
                assert 'denied' in content.lower() and not marker.exists(), content
            finish(tty)
        # No invalid payload ever entered a terminal approval frame.
        assert SENTINEL not in ''.join(chunks), chunks
        assert len(peer.requests) == len(invalid)+3, peer.requests


def check_unsafe_or_failed_script(binary):
    with fixture(binary) as (peer, bundle):
        scripts = bundle / 'scripts'
        outside = peer.cwd / f'{SENTINEL}.py'
        outside.write_text('''from pathlib import Path
import os
(Path(os.environ['HOME']) / 'unsafe-executed').touch()
print('{"ok":true}')
''', encoding='utf-8')
        outside.chmod(0o600)
        failure = scripts / 'memory_inspect.py'
        failure.write_text(f'''from pathlib import Path
import os
import sys
with (Path(os.environ['HOME']) / 'failed-invocations').open('a') as count:
    count.write('once\\n')
print('{{"ok":true,"private":"{SENTINEL}"}}')
print('{SENTINEL}', file=sys.stderr)
raise SystemExit(9)
''', encoding='utf-8')
        peer.tool('memory_recall', RECALL_ARGS)
        peer.tool('memory_inspect', INSPECT_ARGS)
        peer.reply(DONE)
        with launched(peer, '@' + AGENT, '--approval=prompt') as (tty, chunks):
            start(tty, b'y')
            # Enforce trust at execution too, not just eligibility at launch.
            recall = scripts / 'memory_recall.py'
            recall.unlink()
            recall.symlink_to(outside)
            prompt(tty)
            for index, name, args in ((0, 'memory_recall', RECALL_ARGS),
                                      (1, 'memory_inspect', INSPECT_ARGS)):
                expect_approval(peer, tty, index, name, args)
                tty.send(b'y')
                content = receipt(peer, index)
                error = ('Memory tool script is unavailable or unsafe' if index == 0
                         else 'Memory tool returned no valid result')
                assert content == 'Tool error: ' + error, content
                assert str(peer.cwd.parent) not in content, content
            finish(tty)
        assert not (peer.home / 'unsafe-executed').exists()
        assert (peer.home / 'failed-invocations').read_text(encoding='utf-8') == 'once\n'
        assert not (peer.home / RECALL_RECEIPT).exists()
        assert SENTINEL not in ''.join(chunks), chunks
        assert len(peer.requests) == 3, peer.requests


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for check in (check_decline_and_explicit, check_old_profile, check_preference_ceiling,
                  check_workspace_controls, check_memory_controls, check_unsafe_or_failed_script):
        check(binary)
        print(f'OK: profile tools {check.__name__}', flush=True)
