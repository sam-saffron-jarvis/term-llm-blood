#!/usr/bin/env python3
"""Fail-closed and disclosure controls via disposable, native PTY conversations."""

import json
import os
import signal
import sqlite3
import stat
import sys
import time

from continuity_fixture import (ContinuityFixture, MODEL, PROFILE, SYSTEM, calls, enable_continuity, enable_profile,
                         last_user, replay, require_binary, send, tool_names)
from chat_session_fixture import Terminal


def companion(fx, sid):
    return fx.db.with_name(f'{fx.db.name}.b5a-{sid}.json')


def step(tty, prompt, text):
    send(tty, prompt)
    tty.expect(text, timeout=4)
    tty.expect_idle(timeout=3)


def refused(fx, sid, diagnostic, *args):
    before = fx.posts
    argv = [fx.binary, 'chat', '--session-db', str(fx.db), '--resume=' + sid,
            *args, '--prompt', 'must not send anything']
    tty = Terminal(fx.binary, argv, fx.env, fx.cwd, 44, 166)
    try:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.code = os.waitstatus_to_exitcode(status)
                break
            tty.read(.02)
        screen = tty.screen()
        assert tty.code == 1 and diagnostic in screen.lower(), (tty.code, diagnostic, screen)
        assert fx.posts == before
    finally:
        tty.close()


def private_store(binary):
    # No agent: first save must still use the private v1 table layout. A
    # process interruption after a checkpoint must not require an exit hook.
    with ContinuityFixture(binary, lambda body, i: f'Private answer {i}.') as fx:
        with fx.launch(agent=None) as tty:
            tty.expect_idle()
            send(tty, '/continuity on')
            tty.expect('Enable operational continuity?')
            tty.send(b'n')
            tty.expect('Continuity declined.')
            step(tty, 'Visible only.', 'Private answer 0.')
            step(tty, '/continuity on', 'before the first turn')
            send(tty, '/quit')
        assert not list(fx.cwd.glob('*.b5a-*'))
        with sqlite3.connect(fx.db) as db:
            assert db.execute('SELECT version FROM schema_version').fetchone() == (87,)
            assert db.execute('SELECT count(*) FROM sessions').fetchone() == (1,)
        argv = [fx.binary, 'chat', '--session-db', str(fx.db)]
        tty = Terminal(fx.binary, argv, fx.env, fx.cwd, 44, 166)
        try:
            enable_continuity(tty, fx)
            step(tty, 'Plan a private meadow survey.', 'Private answer 1.')
            step(tty, '/save Survey', 'Saved session')
            sid = fx.session_id('#2')
            file = companion(fx, sid)
            saved = file.read_bytes()
            assert stat.S_IMODE(file.stat().st_mode) == 0o600
            os.kill(tty.pid, signal.SIGKILL)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                pid, status = os.waitpid(tty.pid, os.WNOHANG)
                if pid:
                    tty.code = os.waitstatus_to_exitcode(status)
                    break
                tty.read(.01)
            assert tty.code == -signal.SIGKILL
        finally:
            tty.close()
        assert file.read_bytes() == saved
        with fx.launch('--resume=' + sid, agent=None) as tty:
            tty.expect_idle()
            step(tty, '/continuity', 'working context restored')
            step(tty, 'Continue the meadow survey.', 'Private answer 2.')
            assert 'Plan a private meadow survey.' in str(fx.requests[-1]['input'])
            assert 'Visible only.' not in str(fx.requests[-1]['input'])
            step(tty, '/continuity off', 'local companion removed')
            assert not file.exists()
            step(tty, 'Continue without continuity.', 'Private answer 3.')
            send(tty, '/quit')
        assert not file.exists()
        with sqlite3.connect(fx.db) as db:
            assert db.execute('SELECT version FROM schema_version').fetchone() == (87,)
            assert db.execute("SELECT count(*) FROM messages WHERE role='user'").fetchone() == (4,)
        # A new profile conversation in an already-private store binds via
        # the companion, without adding a pretend owner column or migrating.
        with fx.launch() as tty:
            enable_continuity(tty, fx)
            step(tty, 'Start a new survey.', 'Private answer 4.')
            send(tty, '/quit')
        profile_id = fx.session_id('#3')
        updated = 'Use the latest installed survey instructions.'
        (fx.bundle / 'system.md').write_text(updated + '\n')
        with fx.launch('--resume=' + profile_id, '-p', 'chatgpt:' + MODEL, agent=None) as tty:
            tty.expect_idle()
            step(tty, 'Continue that survey.', 'Private answer 5.')
            wire = str(fx.requests[-1]['input'])
            assert updated in wire and SYSTEM not in wire and 'meadow survey' not in wire
            assert not tool_names(fx.requests[-1])
            send(tty, '/quit')
        with sqlite3.connect(fx.db) as db:
            assert db.execute('SELECT version FROM schema_version').fetchone() == (87,)


def ownership(binary):
    with ContinuityFixture(binary, lambda body, i: f'Owner response {i}.') as fx:
        with fx.launch() as tty:
            enable_continuity(tty, fx)
            step(tty, 'Retain this ownership check.', 'Owner response 0.')
            send(tty, '/quit')
        sid = fx.session_id()
        file = companion(fx, sid)
        saved = file.read_bytes()
        assert json.loads(saved)['record']['owner'] == PROFILE
        assert SYSTEM.encode() not in saved
        refused(fx, sid, 'different provider or model', '-p', 'ollama')
        refused(fx, sid, 'different provider or model', '-p', 'chatgpt:gpt-6.2-sol-medium')
        refused(fx, sid, 'system-message', '--system-message', 'conflict')
        config = fx.config.read_text()
        fx.config.write_text(config.replace('allowed_models: [gpt-6.2-sol]', 'allowed_models: [gpt-6.2-other]'))
        refused(fx, sid, 'allowed_models')
        fx.config.write_text(config)
        refused(fx, sid, 'cannot be combined', '--agent', 'fixture-observer')
        moved = fx.bundle.with_name('disabled-profile')
        fx.bundle.rename(moved)
        refused(fx, sid, 'continuity owner')
        moved.rename(fx.bundle)
        file.chmod(0o644)
        refused(fx, sid, 'continuity unavailable')
        file.chmod(0o600)
        file.write_bytes(b'{"broken":')
        refused(fx, sid, 'continuity unavailable')
        file.write_bytes(saved.replace(b'Retain this', b'Change this'))
        refused(fx, sid, 'continuity stale')
        file.unlink()
        file.symlink_to(fx.db)
        refused(fx, sid, 'continuity unavailable')
        file.unlink()
        file.write_bytes(saved)
        file.chmod(0o600)
        with sqlite3.connect(fx.db) as db:
            assert db.execute('SELECT version FROM schema_version').fetchone() == (87,)
            db.execute('UPDATE sessions SET agent=? WHERE id=?', ('fixture-observer', sid))
        refused(fx, sid, 'continuity stale')
        with sqlite3.connect(fx.db) as db:
            db.execute('UPDATE sessions SET agent=?, transcript_rev=transcript_rev+1 WHERE id=?', (PROFILE, sid))
        refused(fx, sid, 'continuity stale')
        assert file.read_bytes() == saved
        file.unlink()
        # A missing file cannot grant the old profile, even when sessions.agent
        # still names it. The existing transcript-only path stays usable.
        with fx.launch('--resume=' + sid, agent=None) as tty:
            tty.expect_idle()
            step(tty, 'Use just the dialogue.', 'Owner response 1.')
            wire = str(fx.requests[-1]['input'])
            assert 'Retain this ownership check.' in wire and SYSTEM not in wire
            assert not tool_names(fx.requests[-1])
            send(tty, '/quit')
        assert not file.exists()


def privacy(binary):
    safe = ('safe-id', 'read_file', {'path': 'field.txt'})
    sensitive = ('filtered-id', 'read_file', {'path': 'report.txt'})
    large = ('bounded-id', 'read_file', {'path': 'lengthy.txt'})
    write = ('rejected-id', 'write_file', {'path': 'refused.txt', 'content': 'Rejected payload.'})
    markers = ('synthetic-aspen', 'oversize-hawthorn', 'attached-sycamore', 'synthetic-poplar')

    def peer(body, i):
        if i == 0:
            return calls(safe, sensitive, large)
        if i == 1:
            assert markers[0] in replay(body, sensitive)
            assert markers[1] in replay(body, large)
            assert 'white willow' in replay(body, safe)
        if i == 2:
            assert markers[2] in last_user(body)
            return 'Attachment check ' + markers[2]
        if i == 3:
            assert markers[3] in last_user(body)
        if i == 4:
            assert tool_names(body) == {'read_file', 'write_file'}
            assert all(m not in str(body) for m in markers)
            assert 'white willow' in replay(body, safe)
            for spec in sensitive, large:
                assert 'omitted' in replay(body, spec)
            return calls(write)
        if i == 5:
            assert 'denied' in replay(body, write).lower()
        return f'Filtered reply {i}.'

    with ContinuityFixture(binary, peer, enabled=('read_file', 'write_file')) as fx:
        (fx.cwd / 'field.txt').write_text('white willow')
        (fx.cwd / 'report.txt').write_text('API_KEY=' + markers[0])
        (fx.cwd / 'lengthy.txt').write_text(markers[1] + '\n' + 'Oak tree in the field.\n' * 240)
        (fx.cwd / 'extra.txt').write_text(markers[2])
        with fx.launch() as tty:
            enable_profile(tty, fx)
            enable_continuity(tty, fx)
            step(tty, 'Read the three reports.', 'Filtered reply 1.')
            # Pinned Go files.go: first attachment needs a directory grant.
            send(tty, '/file extra.txt')
            tty.expect('Directory Access')
            tty.send(b'\r')
            tty.expect('Attached extra.txt')
            step(tty, 'Review the attachment.', 'Attachment check')
            step(tty, 'password=' + markers[3], 'Filtered reply 3.')
            send(tty, '/quit')
        sid = fx.session_id()
        file = companion(fx, sid)
        assert file.stat().st_size < 65536
        for data in (file.read_bytes(), fx.db.read_bytes()):
            assert all(m.encode() not in data for m in markers)
        assert b'white willow' in file.read_bytes()
        assert all(m not in file.read_text() for m in (fx.token, 'Allow write_file?', 'approval_mode', SYSTEM))
        with fx.launch('--resume=' + sid, agent=None) as tty:
            enable_profile(tty, fx)
            send(tty, 'Try a new marker file.')
            tty.expect('Allow write_file?', timeout=5)
            tty.expect('y/n (Esc denies)', timeout=3)
            assert not (fx.cwd / 'refused.txt').exists() and fx.posts == 5
            tty.send(b'n')
            tty.expect('Filtered reply 5.', timeout=5)
            tty.expect_idle()
            send(tty, '/quit')
        assert not (fx.cwd / 'refused.txt').exists()
        assert 'rejected-id' not in file.read_text() and 'Rejected payload.' not in file.read_text()
        with fx.launch('--resume=' + sid, agent=None) as tty:
            tty.expect_idle()
            # Lost generation during a live chat must prevent stale transmission.
            file.unlink()
            step(tty, 'Do not send stale state.', 'request not sent')
            assert fx.posts == 6
            # Pinned Go streaming.go keeps a refused draft. If it is still
            # in the editor rather than /unsent, leaving requires clearing it.
            if 'Do not send stale state.' in tty.screen():
                tty.send(b'\x1b')
                tty.expect('Type a message')
            send(tty, '/quit')


if __name__ == '__main__':
    binary = require_binary(sys.argv)
    private_store(binary)
    ownership(binary)
    privacy(binary)
    print('OK: consent, private v1/v2 interruption and removal, v87 stale ownership, privacy and fresh denial')
