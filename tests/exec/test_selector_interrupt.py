"""Process signals (rather than typed Ctrl-C) must also release raw mode."""
import os, signal, termios
from selector_driver import Session
for delay, marker in [(0, 'something else...'), (4, 'esc to cancel')]:
    for sig in [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT]:
        with Session(delay=delay,stdout_pipe=True) as s:
            s.expect(marker)
            os.kill(s.pid,sig)
            assert s.finish(timeout=2) in (0,1), s.text
            assert not s.stdout
            flags = termios.tcgetattr(s.fd)[3]
            assert (flags & termios.ICANON) and (flags & termios.ECHO)
            assert s.raw.rfind(b'\x1b[?25h') > s.raw.rfind(b'\x1b[?25l') >= 0
print('OK: interrupts restored display and termios')
