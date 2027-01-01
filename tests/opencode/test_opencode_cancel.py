"""Cancellation before route discovery completes must not submit the pending turn."""
import signal
import subprocess
import sys
import threading
from opencode_fixture import OC, answer

with OC(sys.argv[1]) as f:
    arrived=threading.Event()
    release=threading.Event()
    class Block(dict):
        def items(self):
            arrived.set()
            release.wait(10)
            return super().items()
    original=f.discovery
    f.discovery=Block(original)
    f.turns=[answer('ok')]
    args=['ask','--text','--no-spinner','-p','opencode-go:deepseek-v4.1-flash-max','hello']
    proc=subprocess.Popen([f.binary,*args],cwd=f.root,env=f.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        assert arrived.wait(5), 'no discovery'
        proc.send_signal(signal.SIGINT)
        stdout,stderr=proc.communicate(timeout=3)
        assert not stdout and proc.returncode==0 and not f.posts,(proc.returncode,stdout,stderr)
    finally:
        release.set()
        if proc.poll() is None:proc.kill();proc.wait()
    f.discovery=original
    r=f.run(*args)
    assert r.returncode==0 and r.stdout=='ok\n\n' and len(f.posts)==1,(r.returncode,r.stdout,r.stderr)
print('OK: interrupt cancels pending discovery; fresh control posts exactly once')
