"""External SIGINT/SIGTERM quit chat, unlike stopping just its current reply."""
import os
import signal
import time

from chat_driver import Chat


for sig in (signal.SIGINT, signal.SIGTERM):
    for active in (False, True):
        with Chat(['--no-session', '--yolo'], [['late answer']], start=8) as chat:
            if active:
                chat.send('start\r')
                deadline = time.monotonic() + 5
                while not chat.requests and time.monotonic() < deadline:
                    chat.read(.02)
                assert len(chat.requests) == 1, chat.text
            os.kill(chat.pid, sig)
            assert chat.finish(3) == 130, (sig, active, chat.text)
            assert 'cancelled' in chat.text.lower(), (sig, active, chat.text)
            assert 'late answer' not in chat.text
            assert b'\x1b[?1049l' in chat.raw, chat.raw

print('OK: process signals cancel idle and streaming chat, restoring the terminal')
