#!/usr/bin/env python3
"""Recovery negative paths over real PTYs, SQLite, tools, and loopback only."""

from contextlib import closing, contextmanager
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import stat
import sys
import tempfile
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import patch

from background_fixture import BackgroundFixture, MODEL, has_result, opt_in
from teams_fixture import TeamsFixture
from installed_tools_fixture import SCRIPT, TOOL, install_profile
from continuity_fixture import (ContinuityFixture, calls, enable_profile, last_user, replay,
                         require_binary, send, tool_names)
from chat_session_fixture import Terminal
import swarm_fixture
from test_continuity_journey import MOVED_TO, watch_workspace


def enable(tty, fx):
    before = fx.posts
    tty.expect_idle(timeout=4)
    send(tty, '/continuity on')
    tty.expect('Enable operational continuity?', timeout=4)
    tty.expect('y/N (Enter or Esc declines)', timeout=4)
    tty.send(b'y')
    tty.expect('Continuity on', timeout=4)
    tty.expect_idle(timeout=4)
    assert fx.posts == before


def reply(tty, prompt, answer):
    send(tty, prompt)
    tty.expect(answer, timeout=5)
    tty.expect_idle(timeout=4)


def companion(db, sid):
    return db.with_name(f'{db.name}.b5a-{sid}.json')


def companions(root):
    return [path for pattern in ('*.b5a-*.json', '.b5a-*.tmp', '.undo-*.tmp')
            for path in root.rglob(pattern)]


def record_file(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


@contextmanager
def terminal(fx, *argv):
    tty = Terminal(fx.binary, [fx.binary, *map(str, argv)], fx.env, fx.cwd, 44, 166)
    try:
        yield tty
    finally:
        tty.close()


def wait_exit(tty, code):
    deadline = time.monotonic() + 4
    while tty.code is None and time.monotonic() < deadline:
        pid, status = os.waitpid(tty.pid, os.WNOHANG)
        if pid:
            tty.code = os.waitstatus_to_exitcode(status)
        else:
            tty.read(.015)
    assert tty.code == code, (tty.code, code, tty.screen())


def rejected(fx, sid, path, reason):
    before = fx.posts
    # Supplying a prompt catches rejection paths that would silently fall back
    # to sending; no attempt may reach even the controlled loopback peer.
    with terminal(fx, 'chat', '--session-db', path, '--resume=' + sid,
                  '--prompt', 'Do not restart the previous operation.') as tty:
        wait_exit(tty, 1)
        assert reason in tty.screen().lower(), tty.screen()
    assert fx.posts == before


def script_controls(binary):
    phases = ('declined', 'clean', 'revoked')
    prompts = {p: f'Run the fixture script for the {p} exercise.' for p in phases}
    args = {p: {'text': f'Argument canary {secrets.token_hex(10)}', 'count': 1} for p in phases}
    specs = {p: (f'script-{p}', TOOL, args[p]) for p in phases}
    stdout = 'Private script output ' + secrets.token_hex(10)
    cold, cold_reply = 'Review the last saved exchange without running anything.', 'Cold check passed.'
    before_revoke = 'Save a visible checkpoint before revoking continuity.'

    def peer(body, _):
        authored = last_user(body)
        if authored == before_revoke:
            return 'Ready to revoke continuity.'
        if authored == cold:
            assert not tool_names(body)
            wire = json.dumps(body['input'])
            assert prompts['clean'] in wire and 'Verified clean script.' in wire
            assert prompts['declined'] not in wire and prompts['revoked'] not in wire
            assert not any(args[p]['text'] in wire for p in phases)
            assert stdout not in wire and 'Script: ' + SCRIPT not in wire
            assert not any(item.get('call_id') == specs['clean'][0] for item in body['input'])
            assert 'outcome_unknown' not in wire.lower() and 'interrupted' not in wire.lower(), wire
            return cold_reply
        phase, = (key for key in prompts if prompts[key] == authored)
        spec = specs[phase]
        assert TOOL in tool_names(body)
        if not has_result(body, spec):
            return calls(spec)
        assert replay(body, spec).strip() == stdout
        return f'Verified {phase} script.'

    with ContinuityFixture(binary, peer) as fx:
        run_log = install_profile(fx.bundle, enabled=fx.enabled)
        # Keep a proof independent of the wire. The actual subprocess appends
        # once and emits a distinct secret-free stdout canary, neither supplied
        # by the next provider request nor copied into the visible answer.
        script = fx.bundle / SCRIPT
        script.write_text(f'''#!/usr/bin/python3
import json
from pathlib import Path
import sys
with Path(__file__).with_name({run_log.name!r}).open('a') as out:
    print(json.dumps(json.load(sys.stdin)), file=out)
print({stdout!r})
''')
        script.chmod(0o700)

        def run(tty, phase, previous):
            send(tty, prompts[phase])
            tty.expect(f'Allow {TOOL}?', timeout=5)
            tty.expect('y/n (Esc denies)', timeout=4)
            assert fx.posts == previous + 1 and args[phase]['text'] in tty.screen()
            tty.send(b'y')
            tty.expect(f'Verified {phase} script.', timeout=5)
            tty.expect_idle(timeout=4)
            assert fx.posts == previous + 2

        with watch_workspace(fx.cwd) as events:
            with fx.launch() as tty:
                enable_profile(tty, fx, names=(TOOL,))
                send(tty, '/continuity on')
                tty.expect('Enable operational continuity?', timeout=4)
                tty.send(b'n')
                tty.expect('Continuity declined.', timeout=4)
                run(tty, 'declined', 0)
                send(tty, '/quit')
            assert not companions(fx.root)
            assert not [name for name, _ in events() if '.b5a-' in name or '.undo-' in name]

            with fx.launch() as tty:
                enable_profile(tty, fx, names=(TOOL,))
                enable(tty, fx)
                run(tty, 'clean', 2)
                send(tty, '/quit')
            checkpoint, = companions(fx.root)
            assert stat.S_IMODE(checkpoint.stat().st_mode) == 0o600
            assert checkpoint.stat().st_size <= 128 * 1024
            sid = fx.session_id('#2')
            assert checkpoint == companion(fx.db, sid)
            stored = checkpoint.read_text()
            for marker in (stdout, *[entry['text'] for entry in args.values()],
                           fx.token, 'Allow fixture_echo?', 'y/n (Esc denies)', SCRIPT):
                assert marker not in stored, marker
            assert prompts['clean'] in stored
            events()

            with fx.launch('--resume=' + sid, agent=None) as tty:
                tty.expect_idle(timeout=4)
                assert fx.posts == 4
                reply(tty, cold, cold_reply)
                lock = os.open(fx.cwd, os.O_DIRECTORY | os.O_RDONLY)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    snapshot = checkpoint.read_bytes()
                    reply(tty, '/continuity off', 'removal unconfirmed')
                    reply(tty, 'Do not strand this checkpoint.', 'request not sent')
                    assert fx.posts == 5 and checkpoint.read_bytes() == snapshot
                finally:
                    os.close(lock)
                send(tty, '/continuity off')
                tty.expect('local companion removed', timeout=4)
                assert not companions(fx.root)
                send(tty, '/quit')
            assert fx.posts == 5
            assert not companions(fx.root)
            # Exercise the explicit-off (not merely default-off) live path.
            with fx.launch() as tty:
                enable_profile(tty, fx, names=(TOOL,))
                enable(tty, fx)
                reply(tty, before_revoke, 'Ready to revoke continuity.')
                assert len(companions(fx.root)) == 1
                send(tty, '/continuity off')
                tty.expect('local companion removed', timeout=4)
                events()
                run(tty, 'revoked', 6)
                send(tty, '/quit')
            assert not companions(fx.root)
            assert not [name for name, _ in events() if '.b5a-' in name or '.undo-' in name]
            assert [json.loads(line) for line in run_log.read_text().splitlines()] == [args[p] for p in phases]


def failed_marker(binary):
    goal = 'Remember the clean checkpoint.'
    blocked = 'Place the marker only if the operation can be recorded.'
    read_only = 'Report the previous clean checkpoint and do nothing else.'
    spec = ('blocked-effect', 'write_file', {'path': 'vetoed.txt', 'content': secrets.token_hex(16)})
    release = Event()

    def peer(body, _):
        prompt = last_user(body)
        if prompt == goal:
            return 'Checkpoint is ready.'
        if prompt == blocked:
            if has_result(body, spec):
                assert 'wrote' not in replay(body, spec).lower()
                return 'The marker was not written.'
            assert release.wait(5), 'test did not arm the storage veto'
            return calls(spec)
        assert prompt == read_only and not tool_names(body)
        assert goal in str(body['input']) and spec[2]['content'] not in str(body['input'])
        return 'Clean checkpoint still present.'

    with ContinuityFixture(binary, peer, enabled=('write_file',)) as fx:
        destination = fx.cwd / spec[2]['path']
        with watch_workspace(fx.cwd) as events:
            with fx.launch() as tty:
                enable_profile(tty, fx)
                enable(tty, fx)
                reply(tty, goal, 'Checkpoint is ready.')
                sid = fx.session_id()
                checkpoint = companion(fx.db, sid)
                before = checkpoint.read_bytes()
                send(tty, blocked)
                fx.wait_request(1, timeout=4)
                lock = os.open(fx.cwd, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    release.set()
                    # Implementations may reject before raising a modal, or
                    # after fresh approval but before effect dispatch.
                    deadline = time.monotonic() + 5
                    approved = False
                    while time.monotonic() < deadline:
                        screen = tty.screen().lower()
                        if 'allow write_file?' in screen and not approved:
                            tty.send(b'y')
                            approved = True
                        if ('continuity' in screen or 'journal' in screen) and any(
                                notice in screen for notice in ('warning:', 'not confirmed', 'not sent', 'unavailable')):
                            break
                        tty.read(.02)
                    else:
                        raise AssertionError(('missing storage failure warning', tty.screen()))
                    tty.expect_idle(timeout=4)
                    assert before == checkpoint.read_bytes()
                    assert not destination.exists()
                    assert not [name for name, mask in events() if name == destination.name and mask & MOVED_TO]
                    send(tty, '/quit')
                finally:
                    os.close(lock)
            posts = fx.posts
            with fx.launch('--resume=' + sid, agent=None) as tty:
                tty.expect_idle(timeout=4)
                assert fx.posts == posts and not destination.exists()
                reply(tty, read_only, 'Clean checkpoint still present.')
                send(tty, '/quit')
            assert fx.posts == posts + 1 and not destination.exists()
            assert not [name for name, mask in events() if name == destination.name and mask & MOVED_TO]


def commit_gap(binary, *, after_db):
    goal, answer = 'Keep the last confirmed checkpoint.', 'Earlier good exchange confirmed.'
    action, final = 'Create a marker and finish the turn.', 'The new response reached the editor.'
    resume = 'Inspect the available history; do not do any work.'
    spec = ('gap-write', 'write_file', {'path': 'one-marker.txt', 'content': 'nonce ' + secrets.token_hex(10)})
    release = Event()

    def peer(body, index):
        assert last_user(body) == (goal, action, action, resume)[index], body['input']
        if index == 0:
            return answer
        if index == 1:
            return calls(spec)
        if index == 2:
            assert replay(body, spec) == f"Created new file: {(fx.cwd / spec[2]['path']).resolve()} (1 lines)."
            assert release.wait(5), 'test did not arm the commit barrier'
            return final
        assert not tool_names(body)
        wire = json.dumps(body['input'])
        assert goal in wire and answer in wire
        assert (final in wire) == after_db, wire
        if not after_db:
            evidence, = (item['content'] for item in body['input'] if item.get('type') == 'message'
                         and item.get('role') == 'user' and
                         str(item.get('content')).startswith('[Operational Recovery]'))
            assert any('write_file' in line and any(state in line.lower() for state in
                       ('completed', 'interrupted', 'outcome_unknown'))
                       for line in evidence.splitlines()), evidence
            assert 'earlier consent does not authorize' in evidence.lower(), evidence
            assert not any(item.get('call_id') == spec[0] for item in body['input'])
        else:
            assert replay(body, spec) == f"Created new file: {spec[2]['path']} (1 lines)."
            assert 'action write_file:' not in wire, wire
        return 'Gap check passed.'

    with ContinuityFixture(binary, peer, enabled=('write_file',)) as fx:
        with watch_workspace(fx.cwd) as events:
            argv = ['chat', '--session-db', fx.db, '@' + fx.bundle.name]
            with terminal(fx, *argv) as tty:
                enable_profile(tty, fx)
                enable(tty, fx)
                reply(tty, goal, answer)
                sid = fx.session_id()
                checkpoint = companion(fx.db, sid)
                send(tty, action)
                tty.expect('Allow write_file?', timeout=4)
                tty.send(b'y')
                fx.wait_request(2, timeout=4)
                target = fx.cwd / spec[2]['path']
                assert target.read_text() == spec[2]['content']
                assert [mask for name, mask in events() if name == target.name and mask & MOVED_TO] == [MOVED_TO]
                old = checkpoint.read_bytes()

                with closing(sqlite3.connect(fx.db, timeout=1)) as db:
                    # RESERVED writer lock still permits the journal's exact
                    # transcript read but blocks the real SQLite append.
                    db.execute('BEGIN IMMEDIATE')
                    assert db.execute('SELECT user_turns FROM sessions WHERE id=?', (sid,)).fetchone() == (1,)
                    release.set()
                    until = time.monotonic() + 2
                    while time.monotonic() < until:
                        prepared = checkpoint.read_bytes()
                        if prepared != old and final.encode() in prepared:
                            payload = json.loads(prepared)['payload']
                            assert payload['record']['turns'] == 1 and payload['next']['turns'] == 2
                            assert payload['record']['nonce'] == payload['next']['nonce']
                            assert len(payload['append']) == 64
                            break
                        tty.read(.003)
                    else:
                        raise AssertionError(('no pending publication before SQLite append', tty.screen()))
                    if not after_db:
                        os.kill(tty.pid, signal.SIGKILL)
                        wait_exit(tty, -signal.SIGKILL)
                    db.rollback()

                if after_db:
                    tty.expect(final, timeout=4)
                    tty.expect_idle(timeout=4)
                    send(tty, '/quit')
                    tty.finish(timeout=4)
                    # Reconstruct just the crash boundary exactly: same SQLite
                    # inode and committed bytes, genuine pre-append companion
                    # bytes from this process. No fabricated stamp or row.
                    record_file(checkpoint, prepared)
                with closing(sqlite3.connect(fx.db)) as db:
                    assert db.execute('SELECT user_turns FROM sessions WHERE id=?', (sid,)).fetchone() == (
                        2 if after_db else 1,)

            if not after_db:
                # Corrupt and foreign snapshots must not admit any of the
                # interrupted work, let alone replay it.
                record_file(checkpoint, b'{"record":')
                rejected(fx, sid, fx.db, 'continuity')
                record_file(checkpoint, prepared)
                checkpoint.chmod(0o644)
                rejected(fx, sid, fx.db, 'continuity')
                checkpoint.chmod(0o600)
                foreign = fx.cwd / 'copied.db'
                with closing(sqlite3.connect(fx.db)) as source, closing(sqlite3.connect(foreign)) as target_db:
                    source.backup(target_db)
                foreign.chmod(0o600)
                record_file(companion(foreign, sid), prepared)
                rejected(fx, sid, foreign, 'continuity')
                # Changing the current row owner is distinct from a copied DB.
                with closing(sqlite3.connect(fx.db)) as db, db:
                    db.execute('UPDATE sessions SET agent=? WHERE id=?', ('fixture-observer', sid))
                rejected(fx, sid, fx.db, 'continuity')
                with closing(sqlite3.connect(fx.db)) as db, db:
                    db.execute('UPDATE sessions SET agent=?, transcript_rev=transcript_rev+1 WHERE id=?',
                               (fx.bundle.name, sid))
                rejected(fx, sid, fx.db, 'continuity')
                with closing(sqlite3.connect(fx.db)) as db, db:
                    db.execute('UPDATE sessions SET transcript_rev=transcript_rev-1 WHERE id=?', (sid,))

            with fx.launch('--resume=' + sid, agent=None) as tty:
                tty.expect_idle(timeout=4)
                assert fx.posts == 3 and 'Allow write_file?' not in tty.screen()
                reply(tty, resume, 'Gap check passed.')
                send(tty, '/quit')
            assert fx.posts == 4 and target.read_text() == spec[2]['content']
            assert not [name for name, mask in events() if name == target.name and mask & MOVED_TO]


def worker_privacy(binary):
    start, check = 'Run a harmless background fixture.', 'Review the finished worker without starting one.'
    guide, queued = 'Queue private steering in the live worker.', 'Private steering was queued.'
    direction = 'Private steering body ' + secrets.token_hex(8)
    task = 'Private task body ' + secrets.token_hex(8)
    output = 'Private worker output ' + secrets.token_hex(8)
    spawn = ('private-worker', 'spawn_agent', dict(agent_name='developer', prompt=task,
                                                    background=True, model='chatgpt:' + MODEL, cwd='repo'))
    launch_reply = 'Background fixture was launched.'
    release = Event()
    handle = None

    def peer(body, _):
        nonlocal handle
        prompt = last_user(body)
        if prompt == task:
            assert release.wait(15), 'worker reply was not released'
            return output
        if prompt == direction:
            assert release.is_set() and task in str(body['input'])
            return output
        if prompt == start:
            if not has_result(body, spawn):
                return calls(spawn)
            receipt = json.loads(replay(body, spawn))
            handle = receipt['handle']
            return launch_reply
        if prompt == guide:
            steer = ('private-steering', 'continue_agent', dict(handle=handle, generation=1, prompt=direction))
            if not has_result(body, steer):
                return calls(steer)
            receipt = json.loads(replay(body, steer))
            assert receipt['handle'] == handle and receipt['steering'] == 'queued', receipt
            assert receipt['steer_sequence'] == 1 and not release.is_set(), receipt
            return queued
        assert prompt == check and not tool_names(body)
        wire = json.dumps(body['input'])
        assert all(marker not in wire for marker in (task, direction, output, spawn[0], 'private-steering'))
        evidence, = (item['content'] for item in body['input'] if item.get('role') == 'user'
                     and str(item.get('content')).startswith('[Operational Recovery]'))
        assert any(handle in line and 'ended' in line and 'completed' in line
                   for line in evidence.splitlines()), evidence
        assert any(handle in line and 'queued' in line and 'steering sequence 1' in line
                   and 'outcome_unknown' in line for line in evidence.splitlines()), evidence
        return 'Worker privacy verified.'

    stage = Path(__file__).resolve().parents[2]
    local_temp = SimpleNamespace(TemporaryDirectory=partial(tempfile.TemporaryDirectory, dir=stage))
    # Match InstalledToolsFixture's temporary-directory isolation for the background installer.
    with patch.object(swarm_fixture, 'tempfile', local_temp), BackgroundFixture(binary, peer) as fx:
        (fx.cwd / 'repo').mkdir()
        with fx.launch(rows=44, cols=166) as tty:
            opt_in(tty, fx)
            enable(tty, fx)
            send(tty, start)
            tty.expect('Allow spawn_agent?', timeout=5)
            tty.send(b'y')
            tty.expect(launch_reply, timeout=5)
            tty.expect_idle(timeout=4)
            assert handle and handle.startswith('agent-')
            send(tty, guide)
            tty.expect('Allow continue_agent?', timeout=5)
            tty.send(b'y')
            tty.expect(queued, timeout=5)
            tty.expect_idle(timeout=4)
            release.set()
            tty.expect(f'Background {handle} (generation 1) completed.', timeout=5)
            tty.expect_idle(timeout=4)
            send(tty, '/quit')
        checkpoint, = companions(fx.root)
        data = checkpoint.read_text()
        assert handle in data and 'ended' in data, data
        assert 'steering sequence 1' in data
        for marker in (task, direction, output, fx.token, 'Allow spawn_agent?', 'y/n (Esc denies)'):
            assert marker not in data, marker
        with TeamsFixture.launch(fx, '--resume', agent=None, rows=44, cols=166) as tty:
            tty.expect_idle(timeout=4)
            assert fx.posts == 6
            reply(tty, check, 'Worker privacy verified.')
            send(tty, '/quit')
        assert fx.posts == 7


if __name__ == '__main__':
    executable = require_binary(sys.argv)
    script_controls(executable)
    failed_marker(executable)
    commit_gap(executable, after_db=False)
    commit_gap(executable, after_db=True)
    worker_privacy(executable)
    print('OK: declined/revoked capture, clean script privacy, failed action journal, N/N+1 commit gaps, '
          'corrupt/foreign/owner checks, and private historical worker completion')
