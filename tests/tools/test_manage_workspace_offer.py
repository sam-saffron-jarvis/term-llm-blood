#!/usr/bin/env python3
"""Workspace registration derived from path tools, not from the flag spelling.

Pinned Go: tools.TestManageWorkspaceAutomaticRegistration and
FilterToolSpecsForApprovalMode in internal/tools/registry.go.
"""
import json
from pathlib import Path
import tempfile

from ask_driver import Ask, tool
from chat_driver import Chat


def has_workspace(request):
    return any(row['function']['name'] == 'manage_workspace'
               for row in request.get('tools') or [])


def check(surface):
    for selection, mode, expected in [
        ('read_file', 'prompt', True),
        ('write_file', 'prompt', True),
        ('shell,ask_user', 'prompt', False),
        ('manage_workspace', 'prompt', False),
        ('read_file,manage_workspace', 'yolo', False),
    ]:
        args = ('--tools', selection, '--approval', mode)
        if surface == 'ask':
            with Ask(args=args, turns=[['Done OK']], question='hello',
                     start=.02, gap=.01) as s:
                assert s.finish() == 0, (s.stdout, s.stderr)
                assert len(s.requests) == 1, s.requests
                assert has_workspace(s.requests[0]) == expected, (surface, args, s.requests[0])
        else:
            with Chat(args=args, turns=[['Done OK']], start=.02, gap=.01) as s:
                s.send('hello\r')
                s.expect('Done OK', timeout=8)
                assert len(s.requests) == 1, s.requests
                assert has_workspace(s.requests[0]) == expected, (surface, args, s.requests[0])
                assert s.quit() == 0, s.text[-900:]


def check_forged(surface):
    args = ('--tools', 'read_file', '--yolo')
    with tempfile.TemporaryDirectory(prefix='tl-forged-grant-') as tmp:
        base = Path(tmp).resolve()
        note = base / 'secret.txt'
        marker = 'outside workspace marker 8a6b'
        note.write_text(marker)
        calls = [
            ('list', 'manage_workspace', {'action': 'list'}),
            ('grant', 'manage_workspace', {'action': 'grant', 'path': str(base), 'reason': 'model request'}),
            ('read', 'read_file', {'path': str(note)}),
        ]
        if surface == 'ask':
            turns = [[tool(cid, name, json.dumps(params))] for cid, name, params in calls]
            with Ask(args=args, turns=[*turns, ['Done OK']], start=.02, gap=.01) as s:
                assert s.finish() == 0, (s.stdout, s.stderr)
                requests = s.requests
        else:
            turns = [{'calls': [call]} for call in calls]
            with Chat(args=args, turns=[*turns, ['Done OK']], start=.02, gap=.01) as s:
                s.send('hello\r')
                s.expect('Done OK', timeout=8)
                assert s.quit() == 0, s.text[-900:]
                requests = s.requests
        assert len(requests) == 4 and not has_workspace(requests[0]), requests
        results = {m['tool_call_id']: m['content'] for m in requests[-1]['messages'] if m.get('role') == 'tool'}
        for cid in ('list', 'grant'):
            assert any(word in results[cid].lower() for word in ('not enabled', 'not registered', 'unknown tool')), results
        assert marker not in results['read'], results


if __name__ == '__main__':
    for surface in ('ask', 'chat'):
        check(surface)
        check_forged(surface)
    print('OK: manage_workspace follows path capability and effective approval mode')
