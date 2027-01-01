"""Go's explicit @agent: mentions share the chat prompt and steering paths."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'support'))
from chat_driver import Chat


# An unavailable capability must not send the prompt or drop the draft.
with Chat(['--no-session'], [['literal reply']], cols=110) as chat:
    chat.send('Inspect @agent:developer\r')
    chat.expect('Agent mentions are unavailable')
    assert not chat.requests, chat.requests
    chat.send('\x15ordinary prompt\r')
    chat.expect('literal reply')
    assert chat.requests[0]['messages'][-1]['content'] == 'ordinary prompt'
    chat.expect_idle()
    assert chat.quit() == 0

# Disabling mentions in Go makes the explicit token ordinary text again.
with Chat(['--no-session'], [['literal reply']], env={'TERM_LLM_AT_MENTIONS': 'false'}) as chat:
    chat.send('Inspect @agent:developer\r')
    chat.expect('literal reply')
    assert chat.requests[0]['messages'][-1]['content'] == 'Inspect @agent:developer'
    chat.expect_idle()
    assert chat.quit() == 0

# Use the existing typed child capability. A token only adds a request cue;
# this fake provider never calls spawn_agent and no worker should launch.
with Chat(['--no-session', '@developer'], [['working'] * 30, ['answer'], ['next answer']], cols=140) as chat:
    chat.send('Ask @agent:developer and @agent:"developer" to check it.\r')
    chat.expect('working')
    chat.send('Tell @agent:developer to consider the corner case.\r')
    chat.expect('will incorporate')
    chat.expect('answer')
    chat.expect_idle()
    assert len(chat.requests) == 2, chat.requests
    first = chat.requests[0]['messages'][-1]['content']
    steered = chat.requests[1]['messages'][-1]['content']
    for message in (first, steered):
        assert message.count('- "developer"\n') == 1, message
        assert 'Call spawn_agent exactly once' in message, message
    chat.send('Follow-up without a mention.\r')
    chat.expect('next answer')
    assert all('<term_llm_agent_mentions>' not in m.get('content', '')
               for m in chat.requests[2]['messages']), chat.requests[2]
    chat.expect_idle()
    assert chat.quit() == 0

print('OK: @agent delegation cues are validated, route-local and do not launch work')
