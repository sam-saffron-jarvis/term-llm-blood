"""A process signal stops an already-running approved shell, including its children."""
import json
import os
import signal
import time

from ask_driver import Ask, tool
from chat_driver import Chat


command = 'printf start > started.marker; sleep 3; printf late > late.marker'
args = ['--no-session', '--tools', 'shell', '--yolo']
turns = [[tool('shell-1', name='shell', arguments=json.dumps({'command': command}))]]
for driver, expected in ((Ask, 0), (Chat, 130)):
    with driver(args=args, turns=turns) as session:
        if driver is Chat:
            session.send('Run the marker check\r')
        started = session.root / 'started.marker'
        deadline = time.monotonic() + 5
        while not started.exists() and time.monotonic() < deadline:
            session.read(.02)
        assert started.exists(), session.text
        killed_at = time.monotonic()
        os.kill(session.pid, signal.SIGTERM)
        assert session.finish(2) == expected, session.text
        # Let the original sleep finish if the process group escaped cleanup.
        time.sleep(max(0, 3.2 - (time.monotonic() - killed_at)))
        assert not (session.root / 'late.marker').exists(), session.text
        assert len(session.requests) == 1, session.requests

print('OK: SIGTERM stops the approved shell before its delayed file write')
