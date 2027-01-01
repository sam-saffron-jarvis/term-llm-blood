"""Plan calls display their Go checklist instead of a generic compact row."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat

plan = {'explanation': 'moving to tests', 'plan': [
    {'step': 'Inspect patterns', 'status': 'completed'},
    {'step': 'Add tests', 'status': 'in_progress'},
    {'step': 'Run suite', 'status': 'pending'},
]}
with Chat(['--no-session', '--tools', 'update_plan'], [
    {'calls': [('plan', 'update_plan', plan)]}, ['Plan acknowledged.'],
]) as chat:
    chat.send('Plan the verification.\r')
    chat.expect('▌ Updating plan… — moving to tests')
    chat.expect('▌ ✓ Inspect patterns')
    chat.expect('▌ → Add tests')
    chat.expect('▌ ○ Run suite')
    chat.expect('▌ Plan updated — moving to tests')
    chat.expect('Plan acknowledged.')
    chat.expect_idle()
    assert chat.requests[1]['messages'][-1]['content'] == 'Plan updated'
    assert chat.quit() == 0

print('OK: chat update_plan shows normalized status markers and returns the normal tool result')
