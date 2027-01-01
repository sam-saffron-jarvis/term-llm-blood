"""Queued text follows the complete tool batch, not an independent request."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat

# Pinned Go engine_test.go: TestEngineSteering_MultipleSteering.
calls = [('one', 'read_file', {'path': 'sample.txt'}),
         ('two', 'read_file', {'path': 'sample.txt'})]
with Chat(['--no-session', '--tools', 'read_file'],
          [{'text': 'Reading sample.', 'calls': calls}, ['Steered answer'], ['Next answer']],
          gap=.15) as chat:
    (chat.root / 'sample.txt').write_text('steering fixture\n')
    chat.send('Use the sample.\r')
    chat.expect('Reading sample.')
    chat.send('first guidance\rsecond guidance\r')
    chat.expect('❯ first guidance')
    chat.expect('❯ second guidance')
    chat.expect('Steered answer')
    chat.expect_idle()
    assert len(chat.requests) == 2, chat.requests
    messages = chat.requests[1]['messages']
    assert [(msg['role'], msg.get('tool_call_id')) for msg in messages[-5:]] == [
        ('assistant', None), ('tool', 'one'), ('tool', 'two'), ('user', None), ('user', None)]
    assert [msg['content'] for msg in messages[-2:]] == ['first guidance', 'second guidance']
    chat.send('What next?\r')
    chat.expect('Next answer')
    chat.expect_idle()
    assert chat.requests[2]['messages'][:len(messages)] == messages
    assert chat.quit() == 0

print('OK: both guidance messages reach the next model call after both tool results')
