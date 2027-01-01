"""Interrupt while the native Responses SSE request is stalled; no retry, fresh control."""
import signal
import subprocess
import sys
import threading

from opencode_fixture import OC, resp


with OC(sys.argv[1]) as f:
    started = threading.Event()
    release = threading.Event()

    def stalled():
        started.set()
        release.wait(10)
        yield from resp('late')

    f.turns = [stalled()]
    args = ['ask', '--text', '--no-spinner', '-p', 'opencode-go:gpt-6-luna-low', 'hello']
    proc = subprocess.Popen(
        [f.binary, *args], cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert started.wait(5), 'responses request never reached the stalled fixture'
        trace = [(request['method'], request['path']) for request in f.requests]
        discovery = ('GET', '/_proxy/client/v2/providers')
        post = ('POST', '/fixture/oc/responses')
        assert discovery in trace and post in trace and trace.index(discovery) < trace.index(post), trace
        assert len(f.posts) == 1, f.posts
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=3)
        assert proc.returncode == 0 and not stdout and not stderr, (proc.returncode, stdout, stderr)
        assert len(f.posts) == 1, ('interrupted responses request retried', f.posts)
    finally:
        release.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    f.turns = [resp('ok')]
    r = f.run(*args)
    assert r.returncode == 0 and r.stdout == 'ok\n\n', (r.returncode, r.stdout, r.stderr)
    assert len(f.posts) == 2, ('fresh control did not post exactly once', f.posts)
print('OK: interrupt during stalled responses SSE exits quickly with no second POST; fresh control posts once')
