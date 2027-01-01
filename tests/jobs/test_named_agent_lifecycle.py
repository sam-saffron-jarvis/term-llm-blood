#!/usr/bin/env python3
"""Exercise B7a lifecycle with real workers and a held loopback reply (Linux)."""

from contextlib import ExitStack, contextmanager, suppress
import ctypes
import os
from pathlib import Path
import select
import signal
import sys
import time

from named_agent_job_fixture import Fixture

PR_SET_CHILD_SUBREAPER = 36


def children(pid):
    """Only inspect descendants of the test's own serve process."""
    return [int(p) for p in Path(f'/proc/{pid}/task/{pid}/children').read_text().split()]


class Process:
    def __init__(self, pid, stack):
        self.pid = pid
        self.fd = os.pidfd_open(pid)
        stack.callback(os.close, self.fd)
        self.poll = select.poll()
        self.poll.register(self.fd, select.POLLIN)

    def send(self, sig):
        signal.pidfd_send_signal(self.fd, sig)

    def pause(self):
        self.send(signal.SIGSTOP)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            state = next(line for line in Path(f'/proc/{self.pid}/status').read_text().splitlines()
                         if line.startswith('State:'))
            if state.split()[1] == 'T':
                return
            time.sleep(0.01)
        raise AssertionError('scheduler did not stop for crash simulation')

    def wait_for_exit(self, phase):
        assert self.poll.poll(3000), f'{phase}: fixture process {self.pid} is still alive'
        # A hard-killed parent can leave us (the test-local subreaper) to reap it.
        with suppress(ChildProcessError):
            os.waitid(os.P_PIDFD, self.fd, os.WEXITED | os.WNOHANG)

    def cleanup(self):
        if not self.poll.poll(0):
            with suppress(ProcessLookupError):
                self.send(signal.SIGKILL)
        if self.poll.poll(1500):
            with suppress(ChildProcessError):
                os.waitid(os.P_PIDFD, self.fd, os.WEXITED | os.WNOHANG)


@contextmanager
def held_workers(fx):
    """Capture the isolated scheduler and its real self-executable worker."""
    with ExitStack() as fds:
        scheduler_pid, = children(fx.p.pid)
        scheduler = Process(scheduler_pid, fds)
        actor_pid, = children(scheduler_pid)
        actor = Process(actor_pid, fds)
        try:
            yield scheduler, actor
        except BaseException:
            # Kill the owner first so a failing fixture cannot keep dispatching.
            try:
                fx.stop(kill=True)
            finally:
                scheduler.cleanup()
                actor.cleanup()
            raise


def cli_json(fx, *args):
    return fx.cli_json(*args, '--json', '--timeout', '2s')


def start_held(fx, name, **overrides):
    job = fx.create(fx.job(name=name, **overrides))
    run_id = fx.trigger(name)['id']
    fx.wait_held()
    assert len(fx.requests) == 2, 'worker did not reach the real read follow-up'
    return job['id'], run_id


def check_running(fx, job_id, run_id):
    active = cli_json(fx, 'active')
    assert [(r['job_id'], r['run_id'], r['status']) for r in active] == [
        (job_id, run_id, 'running'),
    ], active


def check_terminal(fx, run_id, status, reason):
    fx.wait(run_id)
    run = cli_json(fx, 'run', 'get', run_id)
    assert run['id'] == run_id and run['status'] == status, run
    assert run['attempt'] == 1 and run['exit_reason'] == reason, run
    assert run['started_at'] and run['finished_at'], run
    assert not run.get('response') and not run.get('session_id'), run
    events = cli_json(fx, 'run', 'events', run_id)
    assert all(e['run_id'] == run_id for e in events), events
    kinds = [e['event_type'] for e in events]
    assert kinds and kinds[0] == 'queued' and 'running' in kinds and kinds[-1] == status, kinds
    assert kinds.count('running') == 1 and kinds.count(status) == 1, kinds
    return run, kinds


def check_no_replay(fx, name, run_id):
    # Cross a scheduler tick with the provider gate open. Neither the failed
    # dispatch nor a rejected duplicate may result in new provider requests.
    until = time.monotonic() + 1.15
    while time.monotonic() < until:
        assert len(fx.requests) == 2, 'interrupted run was re-dispatched'
        assert cli_json(fx, 'active') == [], 'interrupted run is active after restart'
        time.sleep(0.08)
    rows = cli_json(fx, 'runs', name)
    assert [r['id'] for r in rows] == [run_id], rows
    assert len(fx.requests) == 2, 'unexpected provider request'


def check_next(fx, name, prior_id):
    new_id = fx.trigger(name)['id']
    assert new_id != prior_id
    fx.wait(new_id)
    run = cli_json(fx, 'run', 'get', new_id)
    assert run['status'] == 'succeeded' and run['response'] == fx.read_answer, run
    assert len(fx.requests) == 4, 'expected one new read and follow-up, no replay'


def cancel(binary):
    name = 'b7a-lifecycle-cancel'
    with Fixture(binary, hold='after_read') as fx:
        try:
            job_id, run_id = start_held(fx, name, concurrency_policy='forbid',
                                        max_concurrent_runs=1)
            with held_workers(fx) as (scheduler, actor):
                check_running(fx, job_id, run_id)
                conflict = fx.cli('trigger', name, '--json', '--timeout', '2s')
                assert conflict.returncode and '409' in conflict.stderr, conflict
                rows = cli_json(fx, 'runs', name)
                assert [r['id'] for r in rows] == [run_id], rows
                result = cli_json(fx, 'run', 'cancel', run_id)
                assert result['id'] == run_id and result['status'] in {
                    'cancel_requested', 'cancelled',
                }, result
                _, kinds = check_terminal(fx, run_id, 'cancelled', 'cancelled')
                assert 'cancel_requested' in kinds, kinds
                fx.wait_disconnected()
                actor.wait_for_exit('cancel')
                assert not scheduler.poll.poll(0), 'cancel stopped the scheduler'
                assert actor.pid not in children(scheduler.pid), 'cancel left a zombie actor'
                assert cli_json(fx, 'active') == []
                assert len(fx.requests) == 2
                fx.release()
                check_next(fx, name, run_id)
        finally:
            fx.release()


def timeout(binary):
    with Fixture(binary, hold='after_read') as fx:
        try:
            _, run_id = start_held(fx, 'b7a-lifecycle-timeout', timeout_seconds=5)
            with held_workers(fx) as (scheduler, actor):
                check_terminal(fx, run_id, 'timed_out', 'timeout')
                fx.wait_disconnected()
                actor.wait_for_exit('run timeout')
                assert not scheduler.poll.poll(0), 'timeout stopped the scheduler'
                assert cli_json(fx, 'active') == [] and len(fx.requests) == 2
        finally:
            fx.release()


def shutdown(binary, *, crash):
    name = 'b7a-lifecycle-crash' if crash else 'b7a-lifecycle-shutdown'
    with Fixture(binary, hold='after_read') as fx:
        try:
            job_id, run_id = start_held(fx, name)
            with held_workers(fx) as (scheduler, actor):
                check_running(fx, job_id, run_id)
                if crash:
                    # Prevent the scheduler from reconciling the active run
                    # on owner disconnect. The restarted scheduler must recover it.
                    scheduler.pause()
                    fx.stop(kill=True)
                    scheduler.send(signal.SIGKILL)
                else:
                    # Wait explicitly (rather than accepting a timeout fallback
                    # from fixture.stop) to prove owner termination is bounded.
                    fx.p.terminate()
                    fx.p.wait(timeout=4)
                    fx.stop()
                scheduler.wait_for_exit('owner shutdown')
                actor.wait_for_exit('owner shutdown')
                fx.wait_disconnected()
                fx.release()
                fx.start()  # the same server configuration, workspace and v2 store
                final, _ = check_terminal(fx, run_id, 'failed', 'worker_lost')
                assert 'interrupt' in final['error'].lower(), final
                check_no_replay(fx, name, run_id)
                check_next(fx, name, run_id)
        finally:
            fx.release()


def reap_orphans():
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not pid:
            time.sleep(0.01)
    raise AssertionError('fixture left an unreaped process')


def deadline_expired(*_):
    raise AssertionError('lifecycle fixture exceeded its 75 second deadline')


def main(binary):
    # Reap only the disposable fixture descendants when their parent dies.
    # This prctl is scoped to the test process; it changes no host settings.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'cannot reap fixture descendants')
    signal.signal(signal.SIGALRM, deadline_expired)
    signal.alarm(75)
    try:
        cancel(binary)
        timeout(binary)
        shutdown(binary, crash=False)
        shutdown(binary, crash=True)
    finally:
        signal.alarm(0)
        reap_orphans()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f'usage: {Path(sys.argv[0]).name} /absolute/term-llm')
    main(sys.argv[1])
    print('OK: no overlap; cancellation, timeout, shutdown, and restart settled real workers')
