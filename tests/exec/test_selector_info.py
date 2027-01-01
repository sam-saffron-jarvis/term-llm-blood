#!/usr/bin/env python3
"""Check that exec info is advisory: python3 -B tests/exec/test_selector_info.py ./term-llm."""

from selector_driver import ITEMS, Session


MARKERS = ('ran-first', 'ran-second', 'ran-third')
SUGGESTIONS = [
    dict(item, command=f"printf '%s' ran > {marker}")
    for item, marker in zip(ITEMS, MARKERS)
]
HELP = 'Writes a test marker.\nIt does not count orders.'


for key, index, dismiss in (('i', 1, b'\x1b'), ('I', 2, b'\r')):
    command = SUGGESTIONS[index]['command']
    with Session(items=SUGGESTIONS, info=HELP, stdout_pipe=True) as s:
        s.expect('something else...')
        for position in range(1, index + 1):
            s.send(b'\x1b[B')
            s.expect('> ' + SUGGESTIONS[position]['command'])
        assert len(s.requests) == 1, s.requests
        assert not any((s.root / marker).exists() for marker in MARKERS)

        s.send(key)
        for line in HELP.splitlines():
            s.expect(line)
        assert len(s.requests) == 2, s.requests
        suggestions_request, help_request = s.requests
        assert help_request['model'] == suggestions_request['model'], help_request
        assert help_request.get('stream') is True, help_request
        assert not help_request.get('tools'), help_request
        prompt = '\n'.join(message['content'] for message in help_request['messages'])
        assert command in prompt, (key, command, prompt)
        for other in SUGGESTIONS:
            if other['command'] != command:
                assert other['command'] not in prompt, prompt
        assert not any((s.root / marker).exists() for marker in MARKERS)

        # Enter on the help screen dismisses it, rather than approving the command.
        s.send(dismiss)
        s.expect('something else...')
        s.send('q')
        assert s.finish() == 0, s.text
        assert len(s.requests) == 2, s.requests
        assert s.stdout == b'', s.stdout
        assert not any((s.root / marker).exists() for marker in MARKERS), s.text

print('OK: i/I request help for the selected command and return without executing')
