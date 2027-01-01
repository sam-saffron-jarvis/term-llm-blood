"""Interrupt while the chat SSE response is stalled must exit quickly without retrying."""
import signal
import subprocess
import sys
import threading

from opencode_fixture import OC, answer


with OC(sys.argv[1]) as f:
    started = threading.Event()
    release = threading.Event()

    def stalled():
        started.set()
        release.wait(10)
        yield from answer('late')

    f.turns = [stalled()]
    args = ['ask', '--text', '--no-spinner', '-p', 'opencode-go:deepseek-v4.1-flash-max', 'hello']
    proc = subprocess.Popen(
        [f.binary, *args], cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert started.wait(5), 'chat request never reached the stalled SSE fixture'
        trace = [(request['method'], request['path']) for request in f.requests]
        discovery = ('GET', '/_proxy/client/v2/providers')
        post = ('POST', '/fixture/oc/chat/completions')
        assert discovery in trace and post in trace and trace.index(discovery) < trace.index(post), trace
        assert len(f.posts) == 1, f.posts
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=3)
        assert not stdout and proc.returncode == 0, (proc.returncode, stdout, stderr)
        assert len(f.posts) == 1, ('interrupted request retried', f.posts)
    finally:
        release.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    f.turns = [answer('ok')]
    r = f.run(*args)
    assert r.returncode == 0 and r.stdout == 'ok\n\n', (r.returncode, r.stdout, r.stderr)
    assert len(f.posts) == 2, ('fresh control did not post exactly once', f.posts)
print('OK: interrupt during stalled SSE exits quickly with no second POST; fresh control posts once')
