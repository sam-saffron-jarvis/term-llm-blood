#!/usr/bin/env python3
"""Run with python3 -B tests/exec/test_info_json.py ./term-llm."""

from info_viewer_driver import Info, ITEMS


command = "printf '%s\\n'  '雪' > info-must-not-run"
items = [ITEMS[0], dict(ITEMS[1], command=command), *ITEMS[2:]]
parts = ['The fixture returned ', 'ordinary JSON.']

with Info(framing='json', parts=parts, items=items) as s:
    s.open(index=1)
    s.expect(''.join(parts))
    s.leave()
    s.send('q')
    assert s.finish() == 0, s.text

    assert len(s.requests) == 2, s.requests
    _, request = s.requests
    assert request.get('stream') is True, request
    assert not request.get('tools'), request
    assert 'tool_choice' not in request, request
    user_messages = [m['content'] for m in request['messages'] if m['role'] == 'user']
    assert user_messages == [f'Explain this command:\n\n```sh\n{command}\n```'], user_messages
    assert not (s.root / 'info-must-not-run').exists(), s.text

print('OK: JSON fallback displays help for the exact selected command without tools')
