#!/usr/bin/env python3
"""Exercise bridge opt-in, authority, admission, and transactions through real PTYs."""
import json
import secrets
import sys

from background_fixture import approve_route
from host_bridge_fixture import (HostBridgeFixture, CODE_TOOLS, PROFILE, TOOL, calls, enable_code,
                         last_user, receipt, require_binary, send, spawn, tool_names)


def turn(tty, prompt, answer):
    send(tty, prompt)
    tty.expect(answer, timeout=7)
    tty.expect_idle(timeout=5)


def defaults(binary):
    def reply(body, _):
        assert not set(CODE_TOOLS).intersection(tool_names(body)), body.get('tools')
        return 'No bridge here.'

    for opts, code, outcome in [((), True, None), (('--tools=none',), True, 'unavailable for this chat.'),
                                 ((), False, 'is not allowed by this profile.')]:
        with HostBridgeFixture(binary, reply, code=code) as fx, fx.launch(*opts) as tty:
            tty.expect_idle(timeout=5)
            if outcome:
                turn(tty, '/profile code', 'Code Mode host bridge ' + outcome)
            else:
                enable_code(tty, fx, decision=b'\r')
            assert fx.posts == 0 and not fx.invocations()
            turn(tty, 'Check without grant.', 'No bridge here.')
            assert fx.posts == 1 and not fx.invocations()
            send(tty, '/quit')


def family(binary):
    def reply(body, _):
        assert not set(CODE_TOOLS).intersection(tool_names(body)), body.get('tools')
        return 'No implicit bridge.'

    # Manifest and preference allowlists are independent. An explicit veto
    # at either level invalidates the whole family, not just one control.
    for name in CODE_TOOLS:
        for preference in (False, True):
            extra = f'    {PROFILE}:\n      tools_disabled: [{name}]\n' if preference else ''
            with HostBridgeFixture(binary, reply, config_extra=extra) as fx:
                if not preference:
                    manifest = fx.bundle / 'agent.yaml'
                    prefix, raw = manifest.read_text().split('tools: ', 1)
                    tools = json.loads(raw)
                    del tools['enabled']
                    tools['disabled'] = [name]
                    manifest.write_text(prefix + 'tools: ' + json.dumps(tools) + '\n')
                with fx.launch() as tty:
                    tty.expect_idle(timeout=5)
                    turn(tty, '/profile code', 'Code Mode host bridge is not allowed by this profile.')
                    assert fx.posts == 0 and not fx.invocations()
                    turn(tty, 'Check veto.', 'No implicit bridge.')
                    assert fx.posts == 1 and not fx.invocations()
                    send(tty, '/quit')

    extra = f'    {PROFILE}:\n      tools_enabled: [read_file, spawn_script, {TOOL}]\n'
    with HostBridgeFixture(binary, reply, config_extra=extra) as fx, fx.launch() as tty:
        assert set(fx.enabled) == {'spawn_script', 'read_file'}
        tty.expect_idle(timeout=5)
        turn(tty, '/code on', 'Code Mode cannot be enabled by /code on with this agent profile')
        send(tty, '/profile on')
        tty.expect('Enable installed profile for this chat?', timeout=5)
        assert all(name not in tty.screen() for name in CODE_TOOLS)
        tty.send(b'y')
        tty.expect('Installed profile enabled for this chat.', timeout=5)
        turn(tty, 'Check the bridge.', 'No implicit bridge.')
        send(tty, '/clear')
        tty.expect_idle(timeout=5)
        enable_code(tty, fx)
        assert fx.posts == 1 and not fx.invocations()
        send(tty, '/quit')


def lifecycle(binary):
    nonce = secrets.token_hex(12)
    args = {'text': nonce}
    start = spawn('stage', '''
        const names = Object.keys(tools).sort();
        if (typeof swarm !== 'undefined' || typeof fetch !== 'undefined' || typeof require !== 'undefined') throw Error('globals');
        for (const blocked of ['shell','edit_file','spawn_script','cancel_script','spawn_agent','swarm.run']) {
          let rejected = false;
          try { await tools[blocked]({}); } catch (e) { rejected = true; }
          if (!rejected) throw Error(blocked);
        }
        const denied = await tools.read_file({path:'../outside.txt'});
        if (!denied.isError) throw Error('outside root');
        const r = await tools.read_file({path:'beacon.txt'});
        const v = r.text.split(String.fromCharCode(10))[0].split(': ')[1];
        const result = JSON.parse((await tools.fixture_echo({text:v})).text);
        store('key', result.args.text);
        return {value:load('key'), names};
    ''', max_wait=0)
    first = spawn('stopped', "store('key','cancelled'); await tools.fixture_echo({text:'never'});", max_wait=0)
    fail = spawn('abort', "store('key','failed'); throw Error('discard');")
    verify = spawn('verify', "return load('key');")
    limit = spawn('bound', '''
        for (let i = 0; i < 64; ++i) {
          if ((await tools.read_file({path:'beacon.txt'})).isError) throw Error('read');
        }
        try { await tools.fixture_echo({text:'sixty-fifth'}); } catch(e) { return String(e); }
        throw Error('missing bound');
    ''')
    cases = [start]
    def reply(body, index):
        if last_user(body) == 'After revocation.':
            assert not tool_names(body) and 'Code Mode host bridge' not in json.dumps(body)
            return 'Revoked tools confirmed.'
        assert tool_names(body) == set(CODE_TOOLS) | {'read_file', 'shell', TOOL}
        if index == 0:
            return calls(start)
        r = receipt(body, cases[-1])
        cell = r['cell_id']
        if index == 1:
            assert r['status'] == 'running' and cell and not fx.invocations(), r
            spec = ('poll', 'wait_script', dict(cell_id=cell, max_wait=0))
        elif index == 2:
            assert r['status'] == 'running' and cell == cases[-1][2]['cell_id'] and not fx.invocations(), r
            spec = ('observe', 'wait_script', dict(cell_id=cell, max_wait=6))
        elif index == 3:
            assert r['status'] == 'completed' and json.loads(r['output']) == {'value': nonce, 'names': [TOOL, 'read_file']}, r
            assert fx.invocations() == [args]
            spec = ('again', 'wait_script', dict(cell_id=cell, max_wait=2))
        elif index == 4:
            assert r['status'] == 'completed' and not r['output'], r
            spec = first
        elif index == 5:
            assert r['status'] == 'running' and cell, r
            spec = ('cancel', 'cancel_script', dict(cell_id=cell))
        elif index == 6:
            assert r['status'] == 'cancelled' and not r['output'], r
            spec = fail
        elif index == 7:
            assert r['status'] == 'failed' and 'discard' in r['error'], r
            cases.append(verify)
            return calls(verify, limit)
        else:
            assert index == 8 and r['status'] == 'completed' and r['output'] == nonce, r
            r = receipt(body, limit)
            assert r['status'] == 'failed' and r['error_code'] == 'call_limit', r
            return 'Transactions confirmed.'
        cases.append(spec)
        return calls(spec)

    extra = f'    {PROFILE}:\n      tools_disabled: [edit_file]\n'
    with HostBridgeFixture(binary, reply, enabled=('read_file','edit_file','shell'), config_extra=extra) as fx:
        (fx.cwd/'beacon.txt').write_text(nonce + '\n')
        (fx.cwd.parent/'outside.txt').write_text('not in scope')
        with fx.launch() as tty:
            enable_code(tty, fx)
            send(tty, 'Exercise host controls.')
            approve_route(tty, fx, TOOL, args, 3, contains=('SHA-256:',))
            tty.expect('Transactions confirmed.', timeout=10)
            tty.expect_idle(timeout=5)
            assert fx.posts == 9 and fx.invocations() == [args]
            turn(tty, '/profile off', 'Installed profile disabled for this chat.')
            turn(tty, 'After revocation.', 'Revoked tools confirmed.')
            assert fx.posts == 10 and fx.invocations() == [args]
            send(tty, '/quit')


def reset(binary):
    pending = spawn('pending', "store('key','stale'); await tools.fixture_echo({text:'never'});", max_wait=0)
    old = []
    probe = spawn('fresh', "return load('key') ?? 'clean';")
    def peer(body, index):
        if index == 0:
            return calls(pending)
        if index == 1:
            r = receipt(body, pending)
            assert r['status'] == 'running'
            old.append(('old', 'wait_script', {'cell_id': r['cell_id'], 'max_wait': 3}))
            return 'Cell pending.'
        if index == 2:
            return calls(old[0], probe)
        if index == 3:
            expired = receipt(body, old[0])
            assert expired['status'] == 'unknown' and expired['error_code'] == 'unknown_cell', expired
            assert receipt(body, probe)['output'] == 'clean'
            return 'Fresh state confirmed.'
        assert index == 4 and tool_names(body) == {'read_file', TOOL}
        return 'Direct only.'

    with HostBridgeFixture(binary, peer) as fx, fx.launch() as tty:
        enable_code(tty, fx)
        turn(tty, 'Start cell.', 'Cell pending.')
        send(tty, '/clear')
        tty.expect_idle(timeout=5)
        enable_code(tty, fx)
        turn(tty, 'Observe old cell.', 'Fresh state confirmed.')
        turn(tty, '/code off', 'Code Mode off')
        turn(tty, 'Check direct tools.', 'Direct only.')
        assert fx.posts == 5 and not fx.invocations()
        send(tty, '/quit')


if __name__ == '__main__':
    binary = require_binary(sys.argv)
    defaults(binary)
    family(binary)
    lifecycle(binary)
    reset(binary)
    print('OK: bridge opt-in, live roster, ceiling, waits, no replay, cancellation, transactions and revocation')
