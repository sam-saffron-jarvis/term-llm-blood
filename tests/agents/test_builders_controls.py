#!/usr/bin/env python3
"""Builder boundary and negative PTY journeys against a disposable installed profile and loopback proxy."""
import json
from pathlib import Path
import sys
import threading

from builders_fixture import (BuildersFixture, approve_build, calls, has_result, last_user, opt_in,
                        pinned, replay, replay_patch, scratch_empty, workspace_bytes)
from teams_fixture import PROFILE_TOOLS, result, tool_names

QUESTION = 'Check the builder boundaries.'
DONE = 'Builder boundary checks complete.'
COMMAND = 'python3 test.py'
MAX_INPUT = 8 * 1024 * 1024
MAX_ENTRIES = 4096
SINGLE = dict(agent_name='developer', prompt='Check the copy.', cwd='repo', build=True)
TEST = dict(SINGLE, test_command=COMMAND)
PAIR = dict(agents=[dict(agent='developer', prompt=f'Check {i}') for i in range(2)],
            cwd='repo', build=True)


def start(tty, fixture):
    opt_in(tty, fixture)
    tty.send((QUESTION + '\r').encode())


def finish(tty, fixture):
    tty.expect(DONE, timeout=12)
    tty.expect_idle(timeout=4)
    scratch_empty(fixture)
    tty.send(b'/quit\r')


def preflight(binary, attempts, **options):
    def reply(body, index):
        pinned(body)
        assert last_user(body) == QUESTION, 'unexpected worker request'
        if index:
            text = result(body, f'p{index-1}')
            assert text.startswith('Tool error:'), text
        if index == len(attempts):
            return DONE
        name, args = attempts[index]
        return calls((f'p{index}', name, args))

    with BuildersFixture(binary, reply, **options) as fx:
        (fx.cwd / 'repo').mkdir()
        with fx.launch('--approval=auto', rows=40, cols=160) as tty:
            start(tty, fx)
            finish(tty, fx)
            visible = tty.frame.visible_history()
            assert 'Allow spawn_agent?' not in visible and 'Allow swarm_run?' not in visible
        assert fx.posts == len(attempts) + 1


def resume_saved(binary):
    # Resume a saved transcript in the *same* process after launch consent.
    attempts = [('solo', 'spawn_agent', SINGLE), ('team', 'swarm_run', PAIR)]

    def reply(body, index):
        pinned(body)
        schema = {tool['name']: tool['parameters']['properties'] for tool in body['tools']
                  if tool['name'] in ('spawn_agent', 'swarm_run')}
        assert set(schema) == {'spawn_agent', 'swarm_run'}
        for name, properties in schema.items():
            assert 'cwd' in properties, 'lost the workspace reader scope'
            assert ('build' in properties) == (index == 0), (name, index, list(properties))
            assert ('test_command' in properties) == (index == 0)
        wire = json.dumps(body)
        assert 'requests read-only access' in wire
        assert ('Explicit top-level build:true' in wire) == (index == 0)
        assert ('Builder shell is unavailable' in wire) == (index == 0)
        if not index:
            return 'First saved answer.'
        assert last_user(body) == QUESTION and 'First saved answer.' in wire
        if index > 1:
            assert replay(body, attempts[index-2]).startswith('Tool error:')
        return calls(attempts[index-1]) if index <= len(attempts) else DONE

    with BuildersFixture(binary, reply) as fx:
        (fx.cwd / 'repo').mkdir()
        with fx.launch(rows=40, cols=160) as tty:
            opt_in(tty, fx)
            tty.send(b'Save this exchange.\r')
            tty.expect('First saved answer.')
            tty.expect_idle()
            tty.send(b'/new\r')
            tty.send(b'/resume #1\r')
            tty.expect('Resumed session #1')
            tty.send((QUESTION + '\r').encode())
            finish(tty, fx)
            visible = tty.frame.visible_history()
            assert 'Allow spawn_agent?' not in visible and 'Allow swarm_run?' not in visible
        assert fx.posts == 4


def approvals(binary):
    def reply(body, index):
        assert last_user(body) == QUESTION, 'worker launched despite denial'
        if index:
            assert result(body, f'p{index-1}') == 'Tool call denied by user'
        if index == 2:
            return DONE
        return calls((f'p{index}', 'spawn_agent' if not index else 'swarm_run', TEST if not index else PAIR))

    with BuildersFixture(binary, reply) as fx:
        (fx.cwd / 'repo').mkdir()
        with fx.launch('--approval=auto', rows=40, cols=160) as tty:
            start(tty, fx)
            approve_build(tty, fx, 'spawn_agent', TEST, 1, decision=b'\r')
            approve_build(tty, fx, 'swarm_run', PAIR, 2, decision=b'\x1b')
            finish(tty, fx)
        assert fx.posts == 3


# Apply a strictly narrower syscall filter in the disposable fixture process
# only. Simulating a missing Landlock ABI must never start the test program.
NO_LANDLOCK = """#!/usr/bin/python3 -IB
import ctypes as c, errno, os, sys
lib = c.CDLL('libseccomp.so.2')
lib.seccomp_init.restype = c.c_void_p
ctx = c.c_void_p(lib.seccomp_init(0x7fff0000))  # ALLOW except one denied syscall
nr = lib.seccomp_syscall_resolve_name(b'landlock_create_ruleset')
assert ctx and nr >= 0
assert lib.seccomp_rule_add(ctx, 0x50000 | errno.ENOSYS, nr, 0) == 0
assert lib.seccomp_load(ctx) == 0
binary = os.environ.pop('WRAPPER_TARGET')
os.execve(binary, [binary, *sys.argv[1:]], os.environ)
"""


def worker_case(binary, args, request, script='', *, check_tools=None, no_landlock=False,
                refuse=False, value='old\n', **options):
    receipt = []
    launch = ('launch', 'spawn_agent', args)

    def reply(body, index):
        pinned(body)
        if last_user(body) == QUESTION:
            if not has_result(body, launch):
                return calls(launch)
            receipt.append(json.loads(replay(body, launch)))
            return DONE
        assert last_user(body) == SINGLE['prompt']
        if check_tools is not None:
            assert tool_names(body) == check_tools, tool_names(body)
        if index == 1:
            fx.track_scratch(1)
            events = calls(*request)
            if refuse:
                events.insert(-1, dict(type='response.refusal.done', refusal='synthetic refusal'))
            return events
        assert index == 2
        # Deliberately misleading: the native patch and test status must win.
        return 'All changes verified and tests passed.'

    with BuildersFixture(binary, reply, **options) as fx:
        root = fx.cwd / 'repo'
        root.mkdir()
        (root / 'value.txt').write_text(value)
        (root / 'test.py').write_text(script.replace('OUTSIDE_FILE', repr(str(fx.cwd / 'outside.txt'))))
        (root / 'other.py').write_text('print("unapproved script ran")')
        (root / '.hidden').write_text('hidden synthetic fixture')
        (fx.cwd / 'outside.txt').write_text('synthetic outer file')
        (root / 'link').symlink_to(fx.cwd / 'outside.txt')
        fx.env['WRAPPER_SYNTHETIC'] = 'parent-only-value'
        if no_landlock:
            wrapper = fx.root / 'without_landlock.py'
            wrapper.write_text(NO_LANDLOCK)
            wrapper.chmod(0o700)
            fx.env['WRAPPER_TARGET'], fx.binary = fx.binary, str(wrapper)
        original = workspace_bytes(root)
        with fx.launch('--approval=auto', rows=40, cols=160) as tty:
            start(tty, fx)
            approve_build(tty, fx, 'spawn_agent', args, 1)
            finish(tty, fx)
        assert workspace_bytes(root) == original
        assert (fx.cwd / 'outside.txt').read_text() == 'synthetic outer file'
        assert len(receipt) == 1
        return receipt[0]


ISOLATION = '''import os, socket, sys
assert not os.environ.keys() - {'LC_ALL'}
assert not sys.stdin.read()
for fd in range(3, 64):
    try: os.fstat(fd)
    except OSError: continue
    raise AssertionError('extra descriptor')
for probe in (lambda: open(OUTSIDE_FILE), lambda: os.stat(OUTSIDE_FILE),
              lambda: os.listdir('..'), lambda: open('link'), lambda: open('.hidden'),
              lambda: open('value.txt', 'w'), lambda: socket.socket()):
    try: probe()
    except OSError: continue
    raise AssertionError('unexpected access')
assert open('value.txt').read() == 'new\\n'
print('isolation verified', flush=True)
print('x' * 3000)
sys.exit(9)
'''


def negative_workers(binary):
    write = ('write', 'write_file', dict(path='value.txt', content='new\n'))
    run = ('check', 'shell', dict(command=COMMAND))
    refused = worker_case(binary, TEST, [write, run], 'print("unexpected")', refuse=True)
    assert refused['status'] == 'refused' and refused['error'] == 'provider refused', refused
    assert refused['patch']['status'] == 'empty' and refused['test']['status'] == 'not_run'
    blocked = worker_case(binary, TEST, [run], 'print("unexpected")', no_landlock=True)
    assert blocked['status'] == 'failed' and blocked['test']['status'] == 'refused', blocked
    assert not blocked['test']['output'] and blocked['test']['error']
    failed = worker_case(binary, TEST, [write, run], ISOLATION)
    assert failed['status'] == 'failed' and failed['patch']['status'] == 'verified', failed
    assert '+new\n' in failed['patch']['text']
    check = failed['test']
    assert check['status'] == 'failed' and check['output'].startswith('isolation verified\n'), check
    assert check['truncated'] and len(check['output']) == 2048
    frozen = worker_case(binary, TEST, [run, write], 'print("checked the original copy")')
    assert frozen['test']['status'] == 'passed' and frozen['patch']['status'] == 'empty', frozen
    timeout = worker_case(binary, TEST, [run], 'import time\ntime.sleep(20)')
    assert timeout['status'] == 'failed' and timeout['test']['status'] == 'timeout', timeout
    assert timeout['patch']['status'] == 'empty'
    for bad in [('mismatch', 'shell', dict(command='python3 other.py')),
                ('override', 'shell', dict(command=COMMAND, working_dir='..')),
                ('escape', 'write_file', dict(path='../outside.txt', content='bad')),
                ('oversize', 'write_file', dict(path='new.txt', content='x' * (16 * 1024 + 1)))]:
        denied = worker_case(binary, TEST, [write, bad])
        assert denied['status'] == 'failed' and denied['test']['status'] == 'not_run', denied
        assert denied['patch']['status'] == 'empty', 'invalid batch partially dispatched'
    unavailable = worker_case(binary, SINGLE, [run], check_tools={'read_file', 'glob', 'grep', 'edit_file'},
                              preferences={'developer': {'tools_disabled': ['write_file']}})
    assert unavailable['status'] == 'failed' and unavailable['test']['status'] == 'not_run', unavailable
    large = ('large', 'write_file', dict(path='new.txt', content='x' * 9000))
    overflow = worker_case(binary, SINGLE, [large])
    assert overflow['status'] == 'failed' and overflow['patch']['status'] == 'error', overflow
    assert overflow['patch']['text'] == '' and overflow['patch']['error']


def escaped_edit(binary):
    for size in (10007, 16 * 1024):
        # Escape-heavy common lines make a large JSON request but a tiny patch.
        prefix = '\\' * (size - 7) + '\n\n\n\n'
        old, new = prefix + 'old', prefix + 'new'
        args = dict(path='value.txt', old_text=old, new_text=new)
        receipt = worker_case(binary, SINGLE, [('edit', 'edit_file', args)], value=old)
        patch = receipt['patch']
        assert receipt['status'] == 'completed' and patch['status'] == 'verified', receipt
        assert replay_patch(patch['text'], {'value.txt': old.encode()}) == {'value.txt': new.encode()}


def full_snapshot(binary):
    # Fill both source limits, then grow by one byte and one empty file.
    blob = b'x' * MAX_INPUT
    original = {f'input{i}.txt': blob for i in range(3)}
    original.update({'input3.txt': blob[:-4], 'value.txt': b'old\n'})
    original.update({f'empty{i}': b'' for i in range(MAX_ENTRIES - len(original))})
    launch = ('full', 'spawn_agent', SINGLE)
    overwrite = ('large', 'write_file', dict(path='input0.txt', content='bad'))
    edit = ('edit', 'edit_file', dict(path='value.txt', old_text='old', new_text='new!'))
    create = ('create', 'write_file', dict(path='added.txt', content=''))

    def reply(body, index):
        if last_user(body) == QUESTION:
            if not index:
                return calls(launch)
            receipt = json.loads(replay(body, launch))
            patch = receipt['patch']
            assert receipt['status'] == 'completed' and patch['status'] == 'verified', receipt
            assert patch['changed_files'] == 2
            assert replay_patch(patch['text'], original) == original | {'value.txt': b'new!\n', 'added.txt': b''}
            return DONE
        if index == 1:
            fx.track_scratch(1)
            assert workspace_bytes(next(iter(fx.build_roots)) / 'workspace') == original
            return calls(overwrite, edit, create)
        denied = json.loads(replay(body, overwrite))
        assert denied['status'] == 'refused' and '16 KiB' in denied['text'], denied
        assert json.loads(replay(body, edit))['status'] == 'ok'
        assert json.loads(replay(body, create))['status'] == 'ok'
        return 'Edited the small file and added an empty one.'

    with BuildersFixture(binary, reply) as fx:
        repo = fx.cwd / 'repo'
        repo.mkdir()
        for name, data in original.items():
            (repo / name).write_bytes(data)
        with fx.launch(rows=40, cols=160) as tty:
            start(tty, fx)
            approve_build(tty, fx, 'spawn_agent', SINGLE, 1)
            finish(tty, fx)
        assert fx.posts == 4 and workspace_bytes(repo) == original


def invalid_snapshot(binary, issue):
    def reply(body, index):
        assert last_user(body) == QUESTION, 'unsafe copy reached a worker'
        if not index:
            return calls(('unsafe', 'spawn_agent', SINGLE))
        failure = result(body, 'unsafe')
        assert failure.startswith('Tool error:'), failure
        expected = {'swap': 'unavailable', 'hardlink': 'hard-linked',
                    'large': 'byte limit', 'aggregate': 'byte limit', 'entries': 'entry limit'}
        assert expected[issue] in failure, failure
        return DONE

    with BuildersFixture(binary, reply) as fx:
        repo = fx.cwd / 'repo'
        repo.mkdir()
        marker = repo / 'marker.txt'
        marker.write_text('fixture bytes')
        if issue == 'hardlink':
            (fx.cwd / 'other.txt').hardlink_to(marker)
        if issue == 'large':
            with marker.open('wb') as file:
                file.truncate(MAX_INPUT + 1)
        if issue == 'entries':
            for i in range(MAX_ENTRIES):
                (repo / f'empty{i}').touch()
        if issue == 'aggregate':
            marker.write_bytes(b'x')
            for i in range(4):
                with (repo / f'input{i}.txt').open('wb') as file:
                    file.truncate(MAX_INPUT)
        with fx.launch(rows=40, cols=160) as tty:
            start(tty, fx)
            tty.expect('Allow spawn_agent?')
            tty.expect('y/n (Esc denies)')
            assert str(repo) in tty.screen() and fx.posts == 1
            if issue == 'swap':
                repo.rename(fx.cwd / 'moved')
                repo.mkdir()
            tty.send(b'y')
            finish(tty, fx)
            assert fx.posts == 2


def interrupted(binary):
    parked = threading.Event()
    release = threading.Event()

    def reply(body, index):
        if not index:
            return calls(('pending', 'spawn_agent', SINGLE))
        fx.track_scratch(1)
        parked.set()
        assert release.wait(10)
        return 'Late response.'

    with BuildersFixture(binary, reply) as fx:
        (fx.cwd / 'repo').mkdir()
        with fx.launch(rows=40, cols=160) as tty:
            start(tty, fx)
            approve_build(tty, fx, 'spawn_agent', SINGLE, 1)
            try:
                assert parked.wait(6)
                tty.send(b'\x03')
                tty.expect('Cancelled', timeout=6)
                tty.expect_idle(timeout=4)
                scratch_empty(fx)
            finally:
                release.set()
            tty.send(b'/quit\r')
        assert fx.posts == 2


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_builders_controls.py ABS_BINARY')
    binary = sys.argv[1]
    preflight(binary, [('spawn_agent', dict(TEST, test_command='python3 test.py; false')),
                       ('spawn_agent', dict(TEST, build=False)),
                       ('spawn_agent', {k: v for k, v in TEST.items() if k != 'cwd'}),
                       ('spawn_agent', dict(TEST, agent_name='codebase')),
                       ('swarm_run', dict(PAIR, agents=PAIR['agents'] * 2)),
                       ('swarm_run', dict(PAIR, test_command='python3 ../test.py'))])
    preflight(binary, [('spawn_agent', TEST), ('swarm_run', dict(PAIR, test_command=COMMAND))],
              preferences={'developer': {'tools_disabled': ['shell']}})
    preflight(binary, [('spawn_agent', SINGLE), ('swarm_run', PAIR)],
              enabled=[name for name in PROFILE_TOOLS if name not in ('edit_file', 'write_file')])
    approvals(binary)
    resume_saved(binary)
    escaped_edit(binary)
    full_snapshot(binary)
    for issue in ('swap', 'hardlink', 'large', 'aggregate', 'entries'):
        invalid_snapshot(binary, issue)
    negative_workers(binary)
    interrupted(binary)
    print('OK: builder preflight, denial, saved-session switch, restricted profiles, snapshot limits, escaped edits, '
          'invalid batches, OS isolation, failure, timeout, overflow and cleanup')
