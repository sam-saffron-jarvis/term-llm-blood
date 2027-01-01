#!/usr/bin/env python3
"""Negative installed-tool authority checks in real PTYs using only loopback inference."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
import time

from chat_session_fixture import OfflineChat
from test_profile_scope_controls import refused_chat, tools


PROFILE = 'fixture-control'
TOOL = 'fixture_receipt'
DENIED_TOOL = 'fixture_not_allowed'
PROMPT = 'Check the fixture controls.'
ANSWER = 'Fixture control turn complete.'
ENABLED = 'Installed profile enabled for this chat.'
DISABLED = 'Installed profile disabled for this chat.'
CONSENT = 'Enable installed profile for this chat?'
DECLINED = 'Installed profile declined.'
ARGUMENTS = {'text': 'Only the approved call may write its receipt.'}
SCHEMA = {'type': 'object', 'properties': {'text': {'type': 'string'}},
          'required': ['text'], 'additionalProperties': False}
WAIT = 5


def put(path, text):
    path.write_text(text, encoding='utf-8')
    path.chmod(0o600)


def custom(name, **overrides):
    return dict({'name': name, 'description': 'Record synthetic test input.',
                 'script': 'scripts/receipt.py', 'call': 'json', 'timeout_seconds': 2,
                 'input': SCHEMA}, **overrides)


@contextmanager
def fixture(binary, *, bad_call=False):
    with tempfile.TemporaryDirectory(prefix='controls-', dir=Path(__file__).resolve().parents[2]) as tmp:
        with OfflineChat(binary, Path(tmp), rows=42, cols=180) as peer:
            env = peer.env
            for key in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR', 'TMPDIR'):
                target = Path(env.setdefault(key, str(peer.home / key.lower())))
                target.mkdir(mode=0o700)
            env.update(TERM_LLM_OFFLINE='1', XDG_CONFIG_DIRS=env['XDG_CONFIG_HOME'],
                       XDG_DATA_DIRS=env['XDG_DATA_HOME'], NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
                env[key] = env[key.lower()] = env['OLLAMA_HOST']
            config = Path(env['XDG_CONFIG_HOME']) / 'term-llm'
            with (config / 'config.yaml').open('a', encoding='utf-8') as out:
                out.write('chat: {approval_mode: prompt}\nskills: {enabled: false}\n'
                          f'agents:\n  preferences:\n    {PROFILE}:\n'
                          f'      tools_disabled: [shell, {DENIED_TOOL}]\n')
            agents = config / 'agents'
            bundle = agents / PROFILE
            agents.mkdir(mode=0o700)
            bundle.mkdir(mode=0o700)
            scripts = bundle / 'scripts'
            scripts.mkdir(mode=0o700)
            declarations = [custom(TOOL, call='positional' if bad_call else 'json'), custom(DENIED_TOOL)]
            put(bundle / 'agent.yaml', f'name: {PROFILE}\nsession_history: false\n'
                "agents_md: 'false'\nshell: {auto_run: true, allow: ['*']}\n"
                f'tools:\n  enabled: [read_file, shell]\n  custom: {json.dumps(declarations)}\n')
            put(bundle / 'system.md', 'Use only the synthetic control fixtures.\n')
            script = scripts / 'receipt.py'
            peer.marker = peer.home / 'control-receipt'
            put(script, f'''\
#!/usr/bin/python3
import json
from pathlib import Path
import sys

args = json.load(sys.stdin)
with Path({str(peer.marker)!r}).open('a', encoding='utf-8') as out:
    out.write(json.dumps(args) + '\\n')
print(json.dumps({{'ok': True, 'text': args['text']}}))
''')
            script.chmod(0o700)
            yield peer, bundle


def send(tty, line):
    tty.send((line + '\r').encode())


def settle(tty, text):
    tty.expect(text, timeout=WAIT)
    tty.expect_idle(timeout=WAIT)


def no_request(peer, count):
    with peer.cv:
        assert len(peer.requests) == count, peer.requests[count:]


def offer(peer, tty, count, decision=b'y'):
    send(tty, '/profile on')
    tty.expect(CONSENT, timeout=WAIT)
    tty.expect('y/N (Enter or Esc declines)', timeout=WAIT)
    disclosure = tty.screen().rsplit(CONSENT, 1)[1]
    effective = disclosure.split('Scope:', 1)[0]
    assert 'Effective tools:' in effective and TOOL in effective and 'read_file' in effective, effective
    assert DENIED_TOOL not in effective and 'shell' not in effective, effective
    no_request(peer, count)
    assert not peer.marker.exists(), 'a script ran on the capability offer'
    tty.send(decision)
    if decision == b'y':
        settle(tty, ENABLED)
    else:
        settle(tty, DECLINED)
        screen = tty.screen()
        assert ENABLED not in screen and CONSENT not in screen, screen
    no_request(peer, count)


def turn(peer, tty, text=PROMPT, *, enabled=False, expected=None):
    index = len(peer.requests)
    reply = ANSWER + f' ({index + 1})'
    peer.reply(reply)
    send(tty, text)
    settle(tty, reply)
    req = peer.wait_request(index, timeout=WAIT)
    actual = tools(req)
    if expected is None:
        expected = {'read_file', TOOL} if enabled else set()
    assert actual == expected, (expected, actual)
    no_request(peer, index + 1)
    assert not peer.marker.exists(), 'a profile script ran without a tool call'
    return req


def check_startup_and_decline(binary):
    with fixture(binary) as (peer, _):
        for args, attempt, expected in (
            (('--no-search',), True, set()),
            (('@' + PROFILE,), False, set()),
            (('@' + PROFILE, '--tools=none'), True, set()),
            (('@' + PROFILE, '--tools=read_file'), True, {'read_file', 'manage_workspace'}),
        ):
            with peer.launch(*args) as tty:
                tty.expect_idle(timeout=WAIT)
                index = len(peer.requests)
                if attempt:
                    send(tty, '/profile on')
                    tty.expect_idle(timeout=WAIT)
                    screen = tty.screen()
                    assert CONSENT not in screen and ENABLED not in screen, screen
                no_request(peer, index)
                turn(peer, tty, expected=expected)
                send(tty, '/quit')
        for decision in (b'\r', b'\x1b', b'\x1b[200~y\x1b[201~'):
            with peer.launch('@' + PROFILE) as tty:
                tty.expect_idle(timeout=WAIT)
                offer(peer, tty, len(peer.requests), decision)
                turn(peer, tty)
                index = len(peer.requests)
                send(tty, '/profile on')
                settle(tty, 'before the first turn of a fresh chat')
                no_request(peer, index)
                send(tty, '/quit')


def receipt(peer, index):
    request = peer.wait_request(index + 1, timeout=WAIT)
    result = request['messages'][-1]
    assert result['role'] == 'tool' and result['tool_call_id'] == f'call-{index}', result
    return result['content']


def approval(peer, tty, index, args, decision):
    title = f'Allow {TOOL}?'
    tty.expect(title, timeout=WAIT)
    tty.expect('y/n', timeout=WAIT)
    screen = tty.screen().rsplit(title, 1)[1]
    displayed, marker, scope = screen.partition('Scope:')
    assert marker and 'Arguments:' in displayed, screen
    assert 'Script: scripts/receipt.py' in scope and 'SHA-256:' in scope, scope
    rows = [''.join(row) for row in tty.frame.cells]
    lines = [line[2:-1] for line in rows if line.startswith('| ')]
    assert json.loads(''.join(lines).strip()) == args, screen
    with peer.cv:
        assert not peer.cv.wait_for(lambda: len(peer.requests) > index + 1, timeout=.12), screen
    runs_before = peer.marker.read_bytes() if peer.marker.exists() else None
    tty.send(decision)
    return runs_before


def check_policy_and_approval(binary):
    with fixture(binary) as (peer, _):
        # One malformed call, one approved call, then the exact same call denied.
        # Neither session consent nor an earlier per-call approval is reusable.
        peer.tool(TOOL, {'unknown': 'schema canary'})
        peer.tool(TOOL, ARGUMENTS)
        peer.tool(TOOL, ARGUMENTS)
        peer.reply(ANSWER)
        with peer.launch('@' + PROFILE, '--approval=auto') as tty:
            tty.expect_idle(timeout=WAIT)
            offer(peer, tty, 0)
            send(tty, PROMPT)
            actual = tools(peer.wait_request(0, timeout=WAIT))
            assert actual == {'read_file', TOOL}, actual
            invalid = receipt(peer, 0)
            assert invalid.lower().startswith('tool error:') and 'schema canary' not in invalid, invalid
            assert approval(peer, tty, 1, ARGUMENTS, b'y') is None
            approved = json.loads(receipt(peer, 1))
            assert approved == {'ok': True, **ARGUMENTS}, approved
            recorded = approval(peer, tty, 2, ARGUMENTS, b'n')
            assert recorded and [json.loads(line) for line in recorded.splitlines()] == [ARGUMENTS], recorded
            declined = receipt(peer, 2)
            assert 'denied' in declined.lower(), declined
            settle(tty, ANSWER)
            assert peer.marker.read_bytes() == recorded, 'declined call had a script side effect'
            no_request(peer, 4)
            send(tty, '/quit')


def check_invalid_profile_and_script(binary):
    # A valid Go call mode outside the supported subset cannot obtain a grant.
    with fixture(binary, bad_call=True) as (peer, bundle):
        with peer.launch('@' + PROFILE) as tty:
            tty.expect_idle(timeout=WAIT)
            send(tty, '/profile on')
            tty.expect_idle(timeout=WAIT)
            screen = tty.screen()
            assert CONSENT not in screen and ENABLED not in screen, screen
            no_request(peer, 0)
            turn(peer, tty)
            send(tty, '/quit')
        # A malformed trusted-name manifest is a startup error, not a fallback.
        put(bundle / 'agent.yaml', 'tools: [unterminated\n')
        refused_chat(peer, 'malformed installed profile', '@' + PROFILE,
                     expected=('yaml', 'invalid', 'malformed'))

    with fixture(binary) as (peer, bundle):
        script = bundle / 'scripts' / 'receipt.py'
        outside = peer.cwd / 'outside-profile.py'
        peer.tool(TOOL, ARGUMENTS)
        peer.reply(ANSWER)
        with peer.launch('@' + PROFILE) as tty:
            tty.expect_idle(timeout=WAIT)
            offer(peer, tty, 0)
            # Swap to a controlled symlink after session consent. The runner
            # must reject it, whether before the modal or at actual execution.
            script.rename(outside)
            script.symlink_to(outside)
            send(tty, PROMPT)
            title = f'Allow {TOOL}?'
            deadline = time.monotonic() + WAIT
            while len(peer.requests) < 2 and time.monotonic() < deadline:
                if title in tty.screen():
                    assert approval(peer, tty, 0, ARGUMENTS, b'y') is None
                    break
                tty.read(.025)
            problem = receipt(peer, 0)
            assert problem.lower().startswith('tool error:') and str(outside) not in problem, problem
            assert not peer.marker.exists(), 'unsafe script ran'
            settle(tty, ANSWER)
            no_request(peer, 2)
            send(tty, '/quit')


def check_switch_cleanup(binary):
    with fixture(binary) as (peer, _):
        agent = '@' + PROFILE
        # Seed a synthetic saved conversation distinct from the activated one.
        with peer.launch(agent) as tty:
            tty.expect_idle(timeout=WAIT)
            turn(peer, tty, 'Seed one saved fixture turn.')
            send(tty, '/quit')
        for reset in ('/profile off', '/clear', '/new', '/resume #1', '/model ollama:fixture-switch'):
            with peer.launch(agent) as tty:
                tty.expect_idle(timeout=WAIT)
                offer(peer, tty, len(peer.requests))
                # Resume the other conversation directly from a fresh grant.
                # It need not already have made a request in this conversation.
                if reset != '/resume #1':
                    turn(peer, tty, enabled=True)
                index = len(peer.requests)
                send(tty, reset)
                if reset == '/profile off':
                    settle(tty, DISABLED)
                elif reset == '/resume #1':
                    settle(tty, 'Resumed session #1')
                elif reset.startswith('/model '):
                    settle(tty, PROFILE + ' · fixture-switch')
                else:
                    tty.expect_idle(timeout=WAIT)
                no_request(peer, index)
                req = turn(peer, tty, 'Check scope after ' + reset + '.')
                if reset == '/resume #1':
                    assert any(m.get('content') == 'Seed one saved fixture turn.'
                               for m in req['messages']), req['messages']
                if reset.startswith('/model '):
                    assert req['model'] == 'fixture-switch', req['model']
                send(tty, '/quit')
        with peer.launch(agent) as tty:
            tty.expect_idle(timeout=WAIT)
            turn(peer, tty)
            send(tty, '/quit')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_installed_tools_controls.py /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for check in (check_startup_and_decline, check_policy_and_approval,
                  check_invalid_profile_and_script, check_switch_cleanup):
        check(binary)
        print(f'OK: installed tools {check.__name__}', flush=True)
