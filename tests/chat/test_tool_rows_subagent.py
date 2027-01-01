"""A spawn row shows its assignment before approval, not a child output."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat

# Pinned Go internal/ui/spawn_agent_status_test.go: a pending spawn uses the
# working circle. A labelled assignment leads the row (spawn_agent_row.go).
with Chat(['--no-session', '--approval', 'prompt', '--tools', 'spawn_agent,read_file'], [
    {'calls': [('child', 'spawn_agent', {
        'agent_name': 'codebase', 'label': 'Check fixture', 'prompt': 'Private child prompt',
    })]}, ['Launch declined.'],
], cols=120) as chat:
    chat.send('Propose an independent check.\r')
    chat.expect('● Check fixture  @codebase')
    assert 'Private child prompt' not in chat.text.split('Allow spawn_agent?', 1)[0]
    chat.expect('Allow spawn_agent?')
    assert len(chat.requests) == 1
    chat.send('n')
    chat.expect('Launch declined.')
    chat.expect_idle()
    assert len(chat.requests) == 2
    result = chat.requests[1]['messages'][-1]
    assert result['role'] == 'tool' and result['tool_call_id'] == 'child'
    assert 'denied' in result['content'].lower()
    assert chat.quit() == 0

print('OK: a labelled spawn row appears while approval is pending and denial launches no child')
