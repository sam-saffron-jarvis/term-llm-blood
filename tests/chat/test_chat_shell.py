#!/usr/bin/env python3
"""Exercise shell options and the real terminal handoff, without running user RCs."""

import os
import re
import signal
import termios

from chat_driver import Chat


with Chat(cwd="work area", cols=100, rows=24, gap=.01,
          env={"SHELL": "/bin/bash", "BASH_ENV": "startup.sh", "PS1": "TL-SHELL> "},
          files={"work area/startup.sh": "printf BAD-STARTUP > rc-ran\n"},
          turns=[["EDITOR-RESTORED"]]) as s:
    cwd = s.root / "work area"
    s.send("/sh --unknown touch option-ran\r")
    s.expect("unknown /shell option")
    assert not (cwd / "option-ran").exists(), s.text

    s.send("\x1b[200~/shell --no-rc touch paste-ran\x1b[201~\r")
    s.expect("pasted or queued text cannot run a shell")
    assert not (cwd / "paste-ran").exists() and not s.requests, s.text

    start = len(s.raw)
    # Interior spaces inside shell quotes must survive the slash tokenizer.
    s.send("/sh --no-rc test -t 0 && test -t 1 && test -t 2 && stty -a > tty-mode && "
           "printf '%s\\n%s\\n' 'SHELL  OK' \"$TERM_LLM_BASE_DIR\" > run.out; exit 7\r")
    s.expect("Shell exited with status 7.", timeout=8)
    assert (cwd / "run.out").read_text().splitlines() == ["SHELL  OK", str(cwd)], s.text
    assert re.search(r"\bicanon\b", (cwd / "tty-mode").read_text())
    assert "-icanon" not in (cwd / "tty-mode").read_text(), "shell didn't inherit cooked mode"
    assert not (cwd / "rc-ran").exists(), s.text
    raw = s.raw[start:]
    assert raw.find(b"\x1b[?1049l") < raw.find(b"\x1b[?1049h") and b"\x1b[?1049l" in raw, raw
    assert not (termios.tcgetattr(s.fd)[3] & termios.ICANON), s.text

    s.send("/shell --no-rc\r")
    s.expect("TL-SHELL> ", timeout=8)
    # Bash's readline can itself use noncanonical mode at the prompt.
    s.send("printf 'SHELL-IS-INTERACTIVE\\n'; exit\r")
    s.expect("Shell exited.", timeout=8)
    assert "SHELL-IS-INTERACTIVE" in s.text
    assert not (termios.tcgetattr(s.fd)[3] & termios.ICANON), s.text
    assert not s.requests, s.requests

    # Go has separate direct-shell result turns. Until that transport is
    # available, a typed bang command must not run or leak to the model.
    s.send('!touch direct-ran\r')
    s.expect('The ! draft was kept locally.')
    assert not (cwd / 'direct-ran').exists() and not s.requests, s.text
    s.send('\x1b')
    s.expect('Type a message...')

    s.send("post shell draft\r")
    s.expect("EDITOR-RESTORED")
    assert s.requests[0]["messages"][-1]["content"] == "post shell draft", s.requests
    assert s.quit() == 0, s.text

# Bash takes foreground process-group ownership for job control. Terminating
# chat during handoff still reaps it and reclaims the terminal for cleanup.
with Chat(cols=100, rows=24, turns=[], env={"SHELL": "/bin/bash", "PS1": "TL-FOREGROUND> "}) as s:
    s.send("/shell --no-rc\r")
    s.expect("TL-FOREGROUND> ")
    os.kill(s.pid, signal.SIGTERM)
    assert s.finish(timeout=5) == 130, s.text
    assert "cannot restore" not in s.text, s.text
    assert b"\x1b[?1002l" in s.raw and b"\x1b[?2004l\x1b[?1049l" in s.raw, s.raw[-500:]
    assert not s.requests

print("OK: /shell takes over a cooked terminal, preserves raw arguments, honors --no-rc, and restores chat")
