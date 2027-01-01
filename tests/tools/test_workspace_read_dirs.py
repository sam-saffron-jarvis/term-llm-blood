#!/usr/bin/env python3
"""Configured read directories are permissions, not manage_workspace grants."""
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from ask_driver import Ask, tool
from chat_driver import Chat


def result(ask, call_id):
    return next(m['content'] for m in ask.requests[-1]['messages']
                if m.get('tool_call_id') == call_id)


def check():
    with tempfile.TemporaryDirectory(prefix='tl-configured-read-') as tmp:
        base = Path(tmp).resolve()
        reference = base / 'reference'
        reference.mkdir()
        alias = base / 'alias'
        alias.symlink_to(reference, target_is_directory=True)
        allowed = reference / 'allowed.txt'
        allowed.write_text('configured directory marker\n')
        outside = base / 'outside.txt'
        outside.write_text('outside directory marker\n')
        link = reference / 'escape.txt'
        link.symlink_to(outside)
        work = base / 'unapproved.txt'
        path = '.config/term-llm/agents/synth'
        manifest = ('name: synth\ntools: {enabled: [read_file, write_file]}\n'
                    f'read: {{dirs: [{json.dumps(str(alias))}]}}\n')
        files = {f'{path}/agent.yaml': manifest, f'{path}/system.md': 'Synthetic agent.'}
        calls = [
            ('list', 'manage_workspace', {'action': 'list'}),
            ('read', 'read_file', {'path': str(allowed)}),
            ('link', 'read_file', {'path': str(link)}),
            ('denied', 'manage_workspace', {'action': 'grant', 'path': str(base),
                                            'reason': 'The model requests more authority', 'access': 'write'}),
            ('outside', 'read_file', {'path': str(outside)}),
            ('write', 'write_file', {'path': str(work), 'content': 'not approved'}),
        ]
        turns = [[tool(call_id, name, json.dumps(args))] for call_id, name, args in calls]
        turns.append(['Done OK'])
        # The fixture compares filesystem-resolved paths against its temp root.
        with patch.object(tempfile, 'tempdir', str(base)), Ask(
                args=['@synth', '--approval', 'prompt'], files=files, turns=turns,
                question='Read my configured reference.', start=.02, gap=.01) as s:
            assert s.finish() == 0, (s.stdout, s.stderr)
            listing = result(s, 'list')
            assert 'kind=primary' in listing and 'kind=additional' not in listing, listing
            assert str(reference) not in listing, listing
            assert 'configured directory marker' in result(s, 'read')
            assert 'outside directory marker' not in result(s, 'link')
            assert 'denied' in result(s, 'denied').lower(), result(s, 'denied')
            assert 'outside directory marker' not in result(s, 'outside')
            assert not work.exists()


def check_chat_builtin():
    with tempfile.TemporaryDirectory(prefix='tl-sysadmin-read-') as tmp:
        base = Path(tmp).resolve()
        allowed = base / 'pin.txt'
        allowed.write_text('sysadmin declared read marker')
        protected = base / '.ssh' / 'pin.txt'
        protected.parent.mkdir()
        protected.write_text('protected read marker')
        turns = [
            {'calls': [('allowed', 'read_file', {'path': str(allowed)})]},
            {'calls': [('protected', 'read_file', {'path': str(protected)})]},
            ['Done OK'],
        ]
        with Chat(args=('@sysadmin', '--tools', 'read_file', '--approval', 'prompt'),
                  turns=turns, start=.02, gap=.01) as s:
            s.send('hello\r')
            s.expect('Done OK', timeout=8)
            assert not any(t['function']['name'] == 'manage_workspace' for t in s.requests[0]['tools'])
            assert 'sysadmin declared read marker' in result(s, 'allowed')
            assert 'protected read marker' not in result(s, 'protected')
            assert s.quit() == 0, s.text[-900:]


if __name__ == '__main__':
    check()
    check_chat_builtin()
    print('OK: configured reads are not revocable grants, and denied grants add no access')
