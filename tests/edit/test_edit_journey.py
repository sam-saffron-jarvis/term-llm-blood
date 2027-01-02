#!/usr/bin/env python3
"""Drive native edit through both streaming protocols and an actual PTY."""
import json
import os
from pathlib import Path
import stat
import sys

from edit_fixture import EditFixture


TARGET = 'notes.txt'
REQUEST = 'Capitalize the middle line'
ARGS = ('edit', REQUEST, '-f', TARGET)
BEFORE = b'first line\nquiet line\nlast line\n'
AFTER = b'first line\nQUIET LINE\nlast line\n'
REPLY = ('[FILE: notes.txt]\n<<<<<<< SEARCH\nquiet line\n=======\nQUIET LINE\n'
         '>>>>>>> REPLACE\n[/FILE]\n[ABOUT]\nprivate-fixture-summary\n[/ABOUT]\n')
PATCH = ('--- notes.txt\n+++ notes.txt\n@@ -1,3 +1,3 @@\n first line\n'
         '-quiet line\n+QUIET LINE\n last line\n')
TRANSPORTS = ('ollama', 'chatgpt')


def prepare(fx):
    path = fx.root / TARGET
    path.write_bytes(BEFORE)
    path.chmod(0o640)
    return path


def identity(path):
    s = path.stat()
    return (path.read_bytes(), s.st_ino, s.st_mode, s.st_mtime_ns, s.st_ctime_ns,
            sorted(path.parent.iterdir()), path.parent.stat().st_mtime_ns)


def wire(fx):
    assert len(fx.requests) == 1
    (request,) = fx.requests
    assert request['stream'] is True
    assert not {'tools', 'tool_choice', 'parallel_tool_calls'} & request.keys()
    if fx.transport == 'ollama':
        system, user = request['messages']
        assert system['role'] == 'system'
    else:
        system, user = request['input']
        assert system['role'] == 'developer'
        assert request['store'] is False
    assert user['role'] == 'user'
    return request, system['content'], json.loads(user['content'])


def check_interactive(exe, transport, decision, expected_status):
    with EditFixture(exe, transport, REPLY) as fx:
        target = prepare(fx)
        old = identity(target)
        # Keep the original file descriptor open: publication should replace
        # the name atomically, never overwrite bytes in the snapshot's inode.
        with target.open('rb') as original, fx.pty(*ARGS) as cli:
            for line in PATCH.splitlines():
                cli.expect(line)
            cli.expect('Apply? y/n (Esc declines)')
            assert identity(target) == old, 'target changed before approval'
            _, _, user = wire(fx)
            assert user['target'] == TARGET and user['snapshot'] == BEFORE.decode()
            assert user['request'] == REQUEST
            cli.send(decision)
            code, output = cli.finish()
            assert code == expected_status, (transport, decision, code, output)
            assert b'<<<<<<< SEARCH' not in output and b'private-fixture-summary' not in output
            assert original.read() == BEFORE
        if code == 0:
            assert target.read_bytes() == AFTER and target.stat().st_ino != old[1]
            assert stat.S_IMODE(target.stat().st_mode) == 0o640
            assert sorted(fx.root.iterdir()) == [target], 'temporary file not cleaned up'
        else:
            assert identity(target) == old


def check_preview(exe, transport, explicit):
    with EditFixture(exe, transport, REPLY) as fx:
        target = prepare(fx)
        if explicit:
            with fx.pty(*ARGS, '--dry-run') as cli:
                code, output = cli.finish()
                assert code == 0 and PATCH.encode() in output.replace(b'\r\n', b'\n'), output
                assert b'Apply?' not in output and b'private-fixture-summary' not in output
                assert target.read_bytes() == BEFORE
            wire(fx)
            return
        old = identity(target)
        cp = fx.run(*ARGS, input=b'y\n')
        assert (cp.returncode, cp.stdout) == (0, PATCH.encode()), cp
        assert b'preview only' in cp.stderr and b'Apply?' not in cp.stderr
        assert identity(target) == old
        _, _, user = wire(fx)
        assert '[STDIN]\ny\n[/STDIN]' in user['read_only_context']


def check_config_and_context(exe):
    with EditFixture(exe, 'ollama', REPLY) as fx:
        target = prepare(fx)
        (fx.root / '-h').write_text('named context only')
        (fx.root / 'unmentioned.txt').write_text('unmentioned fixture marker')
        with fx.config.open('a') as cfg:
            cfg.write('edit:\n  provider: ollama\n  model: edit-model\n'
                      '  instructions: Config guidance\n  diff_format: udiff\n')
        cp = fx.run('--no-session=false', 'edit', '-fnotes.txt', '-c', '-h',
                    '--diff-format=', '-mCLI guidance', '--dry-run=True', '--', '--help',
                    input=b'additional context')
        assert (cp.returncode, cp.stdout, cp.stderr) == (0, PATCH.encode(), b''), cp
        request, system, user = wire(fx)
        assert request['model'] == 'edit-model'
        assert '<<<<<<< SEARCH' in system
        assert user['guidance'] == 'CLI guidance' and user['request'] == '--help'
        context = user['read_only_context']
        assert '[CONTEXT: -h]\nnamed context only\n[/CONTEXT]' in context
        assert '[STDIN]\nadditional context\n[/STDIN]' in context
        assert 'unmentioned fixture marker' not in context
        assert target.read_bytes() == BEFORE

    with EditFixture(exe, 'chatgpt', PATCH) as fx:
        target = prepare(fx)
        with fx.config.open('a') as cfg:
            cfg.write('edit:\n  provider: ollama\n  model: local-edit-model\n'
                      '  instructions: Config guidance\n  diff_format: udiff\n')
        cp = fx.run(*ARGS, '-pchatgpt', '--dry-run')
        assert (cp.returncode, cp.stdout, cp.stderr) == (0, PATCH.encode(), b''), cp
        request, system, user = wire(fx)
        assert request['model'] == 'gpt-6.2-sol' and request['reasoning'] == {'effort': 'medium', 'summary': 'auto'}
        assert '--- notes.txt\n+++ notes.txt' in system and '<<<<<<< SEARCH' not in system
        assert user['guidance'] == 'Config guidance'
        assert target.read_bytes() == BEFORE


def check_failed_provider(exe, transport, mode):
    with EditFixture(exe, transport, REPLY, mode=mode) as fx:
        target = prepare(fx)
        old = identity(target)
        cp = fx.run(*ARGS)
        assert cp.returncode == 1 and cp.stdout == b'', (transport, mode, cp)
        assert b'edit provider' in cp.stderr and b'Apply?' not in cp.stderr
        for text in (b'private-fixture-summary', b'hidden-provider-error', b'hidden-refusal', b'QUIET LINE'):
            assert text not in cp.stderr, (mode, cp.stderr)
        wire(fx)
        assert identity(target) == old


def check_fit(exe):
    with EditFixture(exe, 'ollama', REPLY) as fx:
        target = prepare(fx)
        old = identity(target)
        with fx.pty(*ARGS) as cli:
            cli.expect('Apply? y/n')
            cli.resize(4, 70)
            cli.send(b'y')
            code, output = cli.finish()
        assert code == 1 and b'cannot show the complete edit' in output, (code, output)
        assert b'--dry-run' in output and identity(target) == old


def check_typeahead(exe):
    def delayed(_):
        assert fx.release.wait(5), 'provider was not released'
        return REPLY

    with EditFixture(exe, 'ollama', delayed) as fx:
        target = prepare(fx)
        old = identity(target)
        with fx.pty(*ARGS) as cli:
            assert fx.started.wait(5), 'provider request did not start'
            cli.send(b'y')  # Not a response to a review prompt.
            fx.release.set()
            cli.expect('Apply? y/n')
            assert identity(target) == old
            cli.send(b'n')
            code, output = cli.finish()
        assert code == 2 and identity(target) == old, (code, output)


def check_help_and_limits(exe):
    with EditFixture(exe, 'ollama', REPLY) as fx:
        target = prepare(fx)
        good_config = fx.config.read_bytes()
        fx.config.write_text('broken: [')
        help_text = fx.run('edit', '--help')
        assert help_text.returncode == 0 and b'--diff-format' in help_text.stdout, help_text
        assert fx.run('help', 'edit').stdout == help_text.stdout
        fx.config.write_bytes(good_config)
        ref = fx.root / 'ref.txt'
        ref.write_bytes(b'x' * (128 * 1024 - 100))
        outside = fx.root.parent / 'outside.txt'
        outside.write_bytes(b'not in the workspace')
        (fx.root / 'link.txt').symlink_to(outside)
        os.link(outside, fx.root / 'hardlink.txt')
        old = identity(target)
        for args, data in (
                ((*ARGS, '--tools=all'), b''),
                ((*ARGS, '--session-db=never.db', '--unknown-edit-flag'), b''),
                ((*ARGS, '-c', 'ref.txt'), b'x' * 100),
                ((*ARGS, '-c', 'ref.txt:1-'), b''),
                ((*ARGS, '-c', 'link.txt'), b''),
                ((*ARGS, '-c', 'hardlink.txt'), b''),
                ((*ARGS, '-c', str(outside)), b''),
                (ARGS, b'\x00')):
            cp = fx.run(*args, input=data)
            assert cp.returncode == 1 and cp.stdout == b'' and cp.stderr, cp
        assert not fx.started.is_set() and not fx.requests
        assert identity(target) == old


def main():
    exe = Path(sys.argv[1]).resolve(strict=True)
    for transport in TRANSPORTS:
        for decision, status in ((b'y', 0), (b'n', 2), (b'\r', 2), (b'\x1b', 2)):
            check_interactive(exe, transport, decision, status)
        for explicit in (False, True):
            check_preview(exe, transport, explicit)
        for mode in ('truncated', 'http_error', 'tool_call', 'refusal'):
            check_failed_provider(exe, transport, mode)
    check_config_and_context(exe)
    check_fit(exe)
    check_typeahead(exe)
    check_help_and_limits(exe)
    print('OK: native edit, both loopback transports: full review, atomic apply, decline, inert previews, and provider rejection; config, context, limits, help, resize')


if __name__ == '__main__':
    main()
