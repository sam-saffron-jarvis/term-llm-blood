#!/usr/bin/env python3
"""Workspace reader denial, authority, root identity and lifecycle in real loopback chat."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading

from readers_fixture import ReadersFixture, READERS, calls as packets, last_user, pinned
from teams_fixture import PROFILE_TOOLS, STARTUP_PROMPT, result, tool, tool_names


WAIT = 6
ROOT = 'repo'
QUESTION = 'Check synthetic workspace controls.'
DONE = 'Synthetic workspace checks finished.'
BOARD = {'board_read', 'board_post'}
OUTSIDE = 'PRIVATE-SIBLING-CANARY needle'
INSIDE = 'APPROVED-FILE-SENTINEL needle'
NOTE = 'nested/note.txt'


def single(prompt='Solo control worker', *, cwd=ROOT, wait=5):
    args = {'agent_name': 'developer', 'prompt': prompt, 'wait': wait}
    if cwd is not None:
        args['cwd'] = cwd
    return args


def team(*prompts, cwd=ROOT):
    args = {'agents': [{'agent': 'developer', 'prompt': p} for p in prompts]}
    if cwd is not None:
        args['cwd'] = cwd
    return args


def setup(fx):
    repo = fx.cwd / ROOT
    (repo / 'nested').mkdir(parents=True)
    (repo / NOTE).write_text(INSIDE + '\n', encoding='utf-8')
    sibling = fx.cwd / 'sibling'
    sibling.mkdir()
    secret = sibling / 'secret.txt'
    secret.write_text(OUTSIDE + '\n', encoding='utf-8')
    (repo / 'alias.txt').symlink_to(secret)
    (repo / 'linked-dir').symlink_to(sibling, target_is_directory=True)
    (fx.cwd / 'root-link').symlink_to(repo, target_is_directory=True)
    return repo



class Flow:
    """Script serial parent calls; route simultaneous worker requests by prompt."""

    def __init__(self, calls, worker=None, *, parent_tools=None):
        self.calls = calls
        self.worker = worker
        self.parent_tools = parent_tools
        self.parent_requests = 0

    def reply(self, body, _index):
        pinned(body)
        if last_user(body) != QUESTION:
            assert self.worker is not None, ('unexpected worker inference', body)
            return self.worker(body)
        assert {'spawn_agent', 'swarm_run'} <= tool_names(body), body
        if self.parent_tools is not None:
            assert READERS & tool_names(body) == self.parent_tools, body
        i = self.parent_requests
        self.parent_requests += 1
        if i:
            self.calls[i - 1][2](result(body, f'parent-{i - 1}'))
        if i == len(self.calls):
            return DONE
        name, args, _ = self.calls[i]
        return tool(name, f'parent-{i}', args() if callable(args) else args)


def rejected(text):
    assert text.startswith('Tool error:'), text
    assert OUTSIDE not in text, text


def denied(text):
    assert 'denied by user' in text.lower(), text


def empty(text):
    assert json.loads(text) == [], text


def finish(tty):
    tty.expect(DONE, timeout=WAIT)
    tty.expect_idle(timeout=WAIT)
    tty.send(b'/quit\r')


@contextmanager
def chat(fx, *, answer=b'y'):
    with fx.launch('--approval=auto', cols=180, rows=42) as tty:
        tty.expect(STARTUP_PROMPT, timeout=WAIT)
        assert not fx.posts, 'provider traffic before session opt-in'
        tty.send(answer)
        tty.expect_idle(timeout=WAIT)
        tty.send((QUESTION + '\r').encode())
        yield tty, tty.frame.writes


def consent(fx, tty, name, args, post_count, *, answer=b'y', readers=(), before_answer=None):
    title, hint = f'Allow {name}?', 'y/n (Esc denies)'
    tty.expect(title, timeout=WAIT)
    tty.expect(hint, timeout=WAIT)
    modal = tty.screen().split(title, 1)[1].split(hint, 1)[0]
    displayed, marker, scope = modal.partition('Scope:')
    assert marker and scope.strip(), modal
    lines = [line[2:] for line in displayed.splitlines() if line.startswith('| ')]
    assert json.loads(''.join(lines)) == (args() if callable(args) else args), modal
    if readers:
        assert ROOT in scope and all(name in scope for name in readers), scope
    assert OUTSIDE not in modal and INSIDE not in modal, modal
    assert fx.posts == post_count, ('worker launched before approval', fx.posts, post_count)
    if before_answer is not None:
        before_answer()
    tty.send(answer)


def check_no_session_opt_in(binary):
    def reply(body, index):
        assert index == 0 and last_user(body) == QUESTION, body
        assert not tool_names(body) & {'spawn_agent', 'continue_agent', 'swarm_run'}, body
        return DONE

    with ReadersFixture(binary, reply) as fx:
        setup(fx)
        with chat(fx, answer=b'\r') as (tty, _):
            finish(tty)
        assert fx.posts == 1


def check_declines(binary):
    solo, crew = single(), team('Denied team A', 'Denied team B')
    flow = Flow([('spawn_agent', solo, denied), ('swarm_run', crew, denied), ('list_agents', {}, empty)])
    with ReadersFixture(binary, flow.reply) as fx:
        setup(fx)
        with chat(fx) as (tty, _):
            consent(fx, tty, 'spawn_agent', solo, 1, answer=b'n', readers=READERS)
            consent(fx, tty, 'swarm_run', crew, 2, answer=b'\x1b', readers=READERS)
            finish(tty)
        assert fx.posts == 4


def check_preflight(binary):
    for name, args in (('spawn_agent', single()), ('swarm_run', team('Rejected A', 'Rejected B'))):
        calls = []
        flow = Flow(calls)
        with ReadersFixture(binary, flow.reply) as fx:
            repo = setup(fx)
            # The parent allows eight tool rounds in one turn.
            wrong = ('.', '', '../work/repo', 'missing', f'{ROOT}/{NOTE}', 'root-link', str(repo), None)
            calls.extend((name, {**args, 'cwd': path}, rejected) for path in wrong)
            with chat(fx) as (tty, frames):
                finish(tty)
                assert f'Allow {name}?' not in ''.join(frames), frames[-4:]
            assert fx.posts == len(calls) + 1


def check_ceilings(binary):
    solo = single('Ceiling solo')
    crew = team('Ceiling team A', 'Ceiling team B')
    read = {'path': NOTE}

    def worker(body):
        prompt = last_user(body)
        names = ({'read_file'} if prompt == solo['prompt'] else BOARD | {'read_file'})
        assert tool_names(body) == names, body
        if body['input'][-1]['type'] == 'function_call_output':
            assert INSIDE in result(body, 'ceiling-read'), body
            return 'Ceiling checked.'
        return tool('read_file', 'ceiling-read', read)

    def completed(text):
        value = json.loads(text)
        for row in value.get('members', [value]):
            assert row['status'] == 'completed' and 'Ceiling checked.' in row['output'], row

    flow = Flow([('spawn_agent', solo, completed), ('swarm_run', crew, completed)], worker,
                parent_tools={'read_file', 'grep'})
    with ReadersFixture(binary, flow.reply, enabled=tuple(n for n in PROFILE_TOOLS if n != 'glob'),
                    preferences={'developer': {'tools_disabled': ['grep']}}) as fx:
        setup(fx)
        with chat(fx) as (tty, _):
            consent(fx, tty, 'spawn_agent', solo, 1, readers={'read_file'})
            consent(fx, tty, 'swarm_run', crew, 4, readers={'read_file'})
            finish(tty)
        assert fx.posts == 9

    calls = [('spawn_agent', solo, rejected), ('swarm_run', crew, rejected)]
    for options in (
        {'enabled': tuple(n for n in PROFILE_TOOLS if n not in READERS)},
        {'preferences': {'developer': {'tools_disabled': sorted(READERS)}}},
    ):
        flow = Flow(calls)
        with ReadersFixture(binary, flow.reply, **options) as fx:
            setup(fx)
            with chat(fx) as (tty, frames):
                finish(tty)
                assert 'Allow spawn_agent?' not in ''.join(frames)
                assert 'Allow swarm_run?' not in ''.join(frames)
            assert fx.posts == 3


def check_absent_scope(binary):
    solo = single('Legacy solo', cwd=None)
    crew = team('Legacy team A', 'Legacy team B', cwd=None)

    def worker(body):
        prompt = last_user(body)
        assert tool_names(body) == (set() if prompt == solo['prompt'] else BOARD), body
        return 'Unscoped worker.'

    def completed(text):
        receipt = json.loads(text)
        for row in receipt.get('members', [receipt]):
            assert row['status'] == 'completed' and row['output'].strip() == 'Unscoped worker.', row

    flow = Flow([('spawn_agent', solo, completed), ('swarm_run', crew, completed)], worker)
    with ReadersFixture(binary, flow.reply) as fx:
        setup(fx)
        with chat(fx) as (tty, _):
            consent(fx, tty, 'spawn_agent', solo, 1)
            consent(fx, tty, 'swarm_run', crew, 3)
            finish(tty)
        assert fx.posts == 6
        assert INSIDE not in json.dumps(fx.requests) and OUTSIDE not in json.dumps(fx.requests)


def check_confinement(binary):
    solo = single('Solo filesystem confinement probe')
    crew = team('Team filesystem confinement probe', 'Team unadvertised write probe')
    reads, forbidden = [], []

    def worker(body):
        prompt = last_user(body)
        first = body['input'][-1]['type'] != 'function_call_output'
        if prompt == solo['prompt']:
            assert tool_names(body) == READERS, body
            if first:
                return packets(reads[0], reads[3], *forbidden)
            assert INSIDE in result(body, 'inside-read'), body
            assert OUTSIDE not in result(body, 'outside-relative'), body
            for tag, name, _ in forbidden:
                assert result(body, tag) == f'Error: tool not registered: {name}', body
            return 'Solo confinement checked.'

        assert tool_names(body) == BOARD | READERS, body
        if prompt == crew['agents'][1]['prompt']:
            assert first, body
            return packets(forbidden[0])
        assert prompt == crew['agents'][0]['prompt'], body
        if first:
            return packets(*reads)
        outcomes = {tag: result(body, tag) for tag, _, _ in reads}
        assert INSIDE in outcomes['inside-read'], outcomes
        assert NOTE in outcomes['inside-glob'], outcomes
        assert NOTE in outcomes['inside-grep'] and INSIDE in outcomes['inside-grep'], outcomes
        assert 'alias.txt' not in outcomes['inside-glob'], outcomes
        for tag, outcome in outcomes.items():
            assert OUTSIDE not in outcome and 'secret.txt' not in outcome, (tag, outcome)
            if tag.startswith('outside-'):
                assert outcome == 'Tool error: workspace read failed', (tag, outcome)
        return packets(forbidden[1])

    def completed(text):
        row = json.loads(text)
        assert row['status'] == 'completed' and 'Solo confinement checked.' in row['output'], row

    def failed(text):
        rows = json.loads(text)['members']
        assert len(rows) == 2, rows
        for row in rows:
            assert row['status'] == 'failed' and 'unadvertised tool' in row['error'], row
            assert not row['output'], row

    flow = Flow([('spawn_agent', solo, completed), ('swarm_run', crew, failed)], worker)
    with ReadersFixture(binary, flow.reply) as fx:
        repo = setup(fx)
        marker = repo / 'shell-marker'
        forbidden.extend([
            ('write-unadvertised', 'write_file', {'path': NOTE, 'content': 'overwrite marker'}),
            ('shell-unadvertised', 'shell', {'command': f"printf blocked > '{marker}'"}),
            ('spawn-unadvertised', 'spawn_agent', single('Disallowed nested worker')),
        ])
        reads.extend([
            ('inside-read', 'read_file', {'path': NOTE}),
            ('inside-glob', 'glob', {'pattern': '**/*.txt'}),
            ('inside-grep', 'grep', {'pattern': 'needle'}),
            ('outside-relative', 'read_file', {'path': '../sibling/secret.txt'}),
            ('outside-absolute', 'read_file', {'path': str(fx.cwd / 'sibling/secret.txt')}),
            ('outside-link', 'read_file', {'path': 'alias.txt'}),
            ('outside-glob', 'glob', {'pattern': '**/*.txt', 'path': '../sibling'}),
            ('outside-grep', 'grep', {'pattern': 'needle', 'path': 'linked-dir'}),
        ])
        with chat(fx) as (tty, frames):
            consent(fx, tty, 'spawn_agent', solo, 1, readers=READERS)
            consent(fx, tty, 'swarm_run', crew, 4, readers=READERS)
            finish(tty)
            assert OUTSIDE not in ''.join(frames)
        assert fx.posts == 8, fx.requests
        assert OUTSIDE not in json.dumps(fx.requests)
        assert not marker.exists()
        assert (repo / NOTE).read_text(encoding='utf-8') == INSIDE + '\n'


def replace(repo):
    repo.rename(repo.with_name('old-repo'))
    repo.mkdir()
    (repo / 'replacement.txt').write_text(OUTSIDE, encoding='utf-8')


def restore(repo):
    repo.rename(repo.with_name('discarded-repo'))
    repo.with_name('old-repo').rename(repo)
    (repo.with_name('discarded-repo') / 'replacement.txt').unlink()
    repo.with_name('discarded-repo').rmdir()


def check_launch_identity(binary):
    solo, crew = single(), team('Replaced team A', 'Replaced team B')
    calls = []
    flow = Flow(calls)
    with ReadersFixture(binary, flow.reply) as fx:
        repo = setup(fx)

        def rejected_swap(text):
            rejected(text)
            restore(repo)

        calls.extend([('spawn_agent', solo, rejected_swap), ('swarm_run', crew, rejected_swap),
                      ('list_agents', {}, empty)])
        with chat(fx) as (tty, _):
            consent(fx, tty, 'spawn_agent', solo, 1, readers=READERS,
                    before_answer=lambda: replace(repo))
            consent(fx, tty, 'swarm_run', crew, 2, readers=READERS,
                    before_answer=lambda: replace(repo))
            finish(tty)
        assert fx.posts == 4


def check_continuation_identity(binary):
    solo = single('Scoped worker with a retained receipt')
    receipt, resume, calls = {}, {}, []

    def worker(body):
        assert last_user(body) == solo['prompt'] and tool_names(body) == READERS, body
        return 'First scoped generation.'

    def first(text):
        receipt.update(json.loads(text))
        assert receipt['status'] == 'completed' and receipt['run_generation'] == 1, receipt
        resume.update(agent_id=receipt['agent_id'], instructions='Try another generation.', wait=5)

    def unchanged(text):
        row, = json.loads(text)
        for key in ('agent_id', 'run_id', 'run_generation', 'status'):
            assert row[key] == receipt[key], (row, receipt)

    calls.extend([('spawn_agent', solo, first), ('continue_agent', lambda: resume, denied),
                  ('continue_agent', lambda: resume, rejected), ('continue_agent', lambda: resume, rejected),
                  ('list_agents', {}, unchanged)])
    flow = Flow(calls, worker)
    with ReadersFixture(binary, flow.reply) as fx:
        repo = setup(fx)
        with chat(fx) as (tty, _):
            consent(fx, tty, 'spawn_agent', solo, 1, readers=READERS)
            consent(fx, tty, 'continue_agent', lambda: resume, 3, readers=READERS, answer=b'n')
            fx.wait_request(3, timeout=WAIT)  # Do not match the just-dismissed modal.
            consent(fx, tty, 'continue_agent', lambda: resume, 4, readers=READERS,
                    before_answer=lambda: replace(repo))
            finish(tty)
        assert fx.posts == 7 and OUTSIDE not in json.dumps(fx.requests)


def check_running_identity(binary):
    # All workers have passed their startup checks. Replace the workspace
    # before answering their first requests, including the same relative file.
    for name, args, count in (('spawn_agent', single(), 1),
                              ('swarm_run', team('East reader', 'West reader'), 2)):
        def swap():
            repo.rename(repo.with_name('retired'))
            (repo / 'nested').mkdir(parents=True)
            (repo / NOTE).write_text(OUTSIDE, encoding='utf-8')

        gate = threading.Barrier(count, action=swap, timeout=WAIT)

        def worker(body):
            if body['input'][-1]['type'] != 'function_call_output':
                gate.wait()
                return packets(('read', 'read_file', {'path': NOTE}),
                               ('list', 'glob', {'pattern': '**/*.txt'}),
                               ('match', 'grep', {'pattern': 'needle'}))
            expected = ('Child workspace no longer identifies the approved directory'
                        if count == 1 else 'Tool error: workspace read failed')
            for key in ('read', 'list', 'match'):
                assert result(body, key) == expected, key
            return 'Stale workspace blocked.'

        def complete(text):
            receipt = json.loads(text)
            rows = receipt.get('members', [receipt])
            assert len(rows) == count
            assert all(row['status'] == 'completed' and row['output'].strip() == 'Stale workspace blocked.'
                       for row in rows), rows

        flow = Flow([(name, args, complete)], worker)
        with ReadersFixture(binary, flow.reply) as fx:
            repo = setup(fx)
            with chat(fx) as (tty, _):
                consent(fx, tty, name, args, 1, readers=READERS)
                finish(tty)
            assert fx.posts == 2 + count * 2 and OUTSIDE not in json.dumps(fx.requests)


def check_cancel_cleanup(binary):
    parked = team('Parked reader A', 'Parked reader B')
    fresh = team('Fresh reader A', 'Fresh reader B')
    recovery = 'Check the workspace again after cancellation.'
    both_parked = threading.Barrier(3, timeout=WAIT)
    release = threading.Event()

    def reply(body, _index):
        pinned(body)
        prompt = last_user(body)
        if prompt == QUESTION:
            assert body['input'][-1].get('role') == 'user', ('cancelled team replayed', body)
            return tool('swarm_run', 'park-team', parked)
        if prompt == recovery:
            if body['input'][-1]['type'] != 'function_call_output':
                return tool('swarm_run', 'fresh-team', fresh)
            rows = json.loads(result(body, 'fresh-team'))['members']
            assert len(rows) == 2 and all(row['status'] == 'completed' for row in rows), rows
            assert all(row['output'] == 'Fresh workspace response.' for row in rows), rows
            return DONE
        assert tool_names(body) == BOARD | READERS, body
        if prompt in {member['prompt'] for member in parked['agents']}:
            both_parked.wait()
            assert release.wait(2 * WAIT), 'cancelled loopback callback not released'
            return 'Late cancelled workspace response.'
        assert prompt in {member['prompt'] for member in fresh['agents']}, body
        return 'Fresh workspace response.'

    with ReadersFixture(binary, reply) as fx:
        setup(fx)
        with chat(fx) as (tty, _):
            try:
                consent(fx, tty, 'swarm_run', parked, 1, readers=READERS)
                both_parked.wait()
                # Linux-only port: inspect only the synthetic chat's process.
                # Keep the peer blocked until proving both processes were reaped.
                proc = Path('/proc') / str(tty.pid)
                children = proc / 'task' / str(tty.pid) / 'children'
                pids = set(children.read_text().split())
                assert len(pids) >= 2, pids
                tty.send(b'\x03')
                tty.expect('Cancelled', timeout=WAIT)
                tty.expect_idle(timeout=WAIT)
                assert not pids.intersection(children.read_text().split()), pids
                assert not any('term-swarm-board' in fd.readlink().name
                               for fd in (proc / 'fd').iterdir()), 'cancelled board FD retained'
                assert fx.posts == 3, fx.requests
            finally:
                release.set()
            tty.send((recovery + '\r').encode())
            consent(fx, tty, 'swarm_run', fresh, 4, readers=READERS)
            finish(tty)
        assert fx.posts == 7 and 'Late cancelled workspace response.' not in json.dumps(fx.requests)


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_readers_controls.py /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    check_no_session_opt_in(binary)
    check_declines(binary)
    check_preflight(binary)
    check_ceilings(binary)
    check_absent_scope(binary)
    check_confinement(binary)
    check_launch_identity(binary)
    check_continuation_identity(binary)
    check_running_identity(binary)
    check_cancel_cleanup(binary)
    print('OK: scoped worker approvals, ceilings, confinement, identity checks, and cleanup')
