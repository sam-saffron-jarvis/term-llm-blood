"""A signal ends ask, rather than treating interruption as a recoverable denial."""
import subprocess, signal, time
from guardian_fixture import Guard, SHELL
with Guard(calls=[SHELL], verdicts=['STALL'], tools='shell',
           cli=('--approval', 'auto'), config='guardian:\n  provider: ollama\n  model: judge\n') as g:
    with subprocess.Popen(g.args('ask')+['--text','Append x to count.txt'],cwd=g.root,env=g.env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
        try:
            deadline=time.monotonic()+5
            while not g.reviews and time.monotonic()<deadline:time.sleep(.01)
            assert len(g.reviews)==1
            p.send_signal(signal.SIGINT)
            output=p.communicate(timeout=2)
            # Pinned Go ask handles a caller cancellation as an ordinary exit.
            assert p.returncode==0,(p.returncode,output)
        finally:
            if p.poll() is None:p.kill()
    assert len(g.main)==1 and not (g.root/'count.txt').exists()
print('OK: interrupted ask review exits normally without a write or another provider call')
