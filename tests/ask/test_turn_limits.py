"""The last provider attempt can answer or execute its calls, never request another turn."""
import json

from ask_driver import Ask, tool


def read(call_id):
    return tool(call_id, arguments='{"path":"fixture.txt"}')


def assert_final_request(s):
    assert len(s.requests) == 2, s.requests
    first, last = s.requests
    assert any(t['function']['name'] == 'read_file' for t in first['tools']), first
    assert last['tools'] == first['tools'], last
    assert last['messages'][-2]['tool_call_id'] == 'read-1', last
    assert last['messages'][-1] == {
        'role': 'user',
        'content': '<developer>\nIMPORTANT: Do not call any tools. Use the information already retrieved and answer directly.\n</developer>',
    }, last


args = ['--no-session', '--yolo', '--tools', 'read_file', '--max-turns=2', '--json']
files = {'fixture.txt': 'probe\n'}
with Ask(args=args, files=files, turns=[[read('read-1')], ['final answer']]) as ask:
    assert ask.finish() == 0, ask.stderr
    assert_final_request(ask)

with Ask(args=args, files=files, turns=[[read('read-1')], [read('read-2')]]) as ask:
    assert ask.finish() == 1, ask.stderr
    assert_final_request(ask)
    events = [json.loads(row) for row in ask.stdout.splitlines()]
    assert [e['type'] for e in events[-5:]] == ['tool.completed', 'phase', 'error', 'stats', 'done'], events
    assert events[-5]['call_id'] == 'read-2' and events[-5]['success'], events
    assert 'out of turns after 2 turns' in events[-4]['phase'], events

print('OK: ask final hint is request-only; exhaustion follows the committed tool batch')
