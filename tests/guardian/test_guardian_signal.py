"""A signal ends ask, rather than treating interruption as a recoverable denial."""
import subprocess, signal, time
from guardian_fixture import Guard
with Guard(verdicts=['STALL']) as g:
    with subprocess.Popen(g.args('ask')+['--text','Write plum to out.txt'],cwd=g.root,env=g.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
        try:
            deadline=time.monotonic()+5
            while not g.reviews and time.monotonic()<deadline:time.sleep(.01)
            assert len(g.reviews)==1
            p.send_signal(signal.SIGINT)
            output=p.communicate(timeout=2)
            assert p.returncode==130,(p.returncode,output)
        finally:
            if p.poll() is None:p.kill()
    assert len(g.main)==1 and not (g.root/'out.txt').exists()
print('OK: interrupted ask review exits 130 without a write or another provider call')
