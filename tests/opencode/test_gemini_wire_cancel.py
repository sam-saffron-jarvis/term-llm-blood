"""Interrupt a stalled native Gemini POST without replay; a fresh call succeeds."""
import signal
import subprocess
import sys
import threading

from opencode_fixture import OC, gem


with OC(sys.argv[1]) as f:
    started = threading.Event()
    release = threading.Event()

    def stalled():
        started.set()
        release.wait(10)
        yield from gem('late')

    f.turns = [stalled()]
    args = ['ask', '--text', '--no-spinner', '-p', 'opencode-go:gemini-4-argon-low', 'hello']
    path = '/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse'
    proc = subprocess.Popen(
        [f.binary, *args], cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        assert started.wait(5), 'Gemini request never reached the stalled fixture'
        assert [post['path'] for post in f.posts] == [path], f.posts
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=3)
        # A user interrupt after streaming starts is a clean stop, not an error.
        assert (proc.returncode, stdout, stderr) == (0, b'', b''), (proc.returncode, stdout, stderr)
        assert len(f.posts) == 1, ('interrupted Gemini request replayed', f.posts)
    finally:
        release.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    f.turns = [gem('ok')]
    r = f.run(*args)
    assert r.returncode == 0 and r.stdout == 'ok\n\n', (r.returncode, r.stdout, r.stderr)
    assert [post['path'] for post in f.posts] == [path, path], f.posts
print('OK: stalled Gemini POST interrupted without replay; fresh control succeeded')
