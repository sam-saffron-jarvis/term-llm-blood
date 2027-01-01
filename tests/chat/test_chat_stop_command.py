"""Go's streaming /stop and /cancel aliases interrupt rather than queue."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat


for alias in ('/stop', '  /CANCEL  '):
    with Chat(['--no-session'], [['streaming'] * 40, ['fresh reply']]) as chat:
        chat.send('first\r')
        chat.expect('streaming')
        chat.send(alias + '\r')
        # Go agentbarrier.StopNotice reports settled Stop, not a generic error.
        chat.expect('Stopped. Use /unsent to recover queued guidance.', timeout=2)
        chat.expect_idle()
        assert len(chat.requests) == 1, chat.requests
        chat.send('fresh prompt\r')
        chat.expect('fresh reply')
        chat.expect_idle()
        assert [req['messages'][-1]['content'] for req in chat.requests] == ['first', 'fresh prompt']
        assert chat.quit() == 0

print('OK: explicit stop aliases cancel the transfer without leaking into a request or draft')
