"""The compact shell row shows a safe explicit description, not the script."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat

with Chat(['--no-session', '--tools', 'shell', '--yolo'], [
    {'calls': [('check', 'shell', {
        'command': 'true; true # INTERNAL_SCRIPT_MARKER', 'description': 'Verify command runner',
    })]}, ['Check finished.'],
]) as chat:
    chat.send('Run the harmless check.\r')
    chat.expect('Verify command runner')
    chat.expect('Check finished.')
    chat.expect_idle()
    assert 'INTERNAL_SCRIPT_MARKER' not in chat.text
    assert chat.quit() == 0

print('OK: a shell task description reaches the compact PTY without exposing its command')
