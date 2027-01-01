#!/usr/bin/env python3
"""Go skill catalog, inline references, activation and bounded resource metadata."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ask_driver import Ask, tool
from chat_driver import Chat


ROOT = '.config/term-llm/skills/'
BODY = 'SKILL-BODY literal $ARGUMENTS[0].'
HIDDEN = 'DISABLED-SKILL-BODY'
RESOURCE = 'RESOURCE CONTENT MUST NOT BE LOADED'
FILES = {
    ROOT + 'guide/SKILL.md': f'---\nname: guide\ndescription: Practice & notes\n---\n{BODY}\n',
    ROOT + 'guide/references/file.md': RESOURCE,
    ROOT + 'hidden/SKILL.md': f'---\nname: hidden\ndescription: Secret skill\n'
                             f'disable-model-invocation: true\n---\n{HIDDEN}\n',
}


def names(request):
    return [spec['function']['name'] for spec in request.get('tools', [])]


def check_runtime():
    calls = [tool('search', 'search_skills', '{"query":"practice"}', index=0),
             tool('activate', 'activate_skill', '{"name":"guide","prompt":"focus"}', index=1),
             tool('denied', 'activate_skill', '{"name":"hidden"}', index=2)]
    question = 'Use $hidden and /guide, then /guide again.'
    with Ask(['--skills=all', '--yolo'], files=FILES, turns=[calls, ['Finished.']],
             question=question, start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.stdout, ask.stderr, ask.requests)
        first, final = ask.requests
        assert [name for name in names(first) if name.endswith('_skill') or name.endswith('_skills')] == [
            'activate_skill', 'search_skills']
        specs = {item['function']['name']: item['function'] for item in first['tools']}
        assert specs['activate_skill']['parameters']['required'] == ['name']
        assert 'After finding a relevant skill, use activate_skill' in specs['search_skills']['description']
        system = first['messages'][0]['content']
        assert '<available_skills>' in system and '<description>Practice &amp; notes</description>' in system
        assert '<name>hidden</name>' not in system and BODY not in system
        inline = first['messages'][-1]['content']
        assert '<developer>' in inline and inline.count(BODY) == 1 and inline.endswith(question)
        assert HIDDEN not in inline and first['messages'] == final['messages'][:len(first['messages'])]
        found, activated, denied = (row['content'] for row in final['messages'] if row['role'] == 'tool')
        assert found == ('Found 1 skill(s) matching "practice":\n\n'
                         '- **guide** — Practice & notes (source: user)\n\n'
                         'Use activate_skill to load any of these skills.')
        assert '**Task context:** focus\n\n---\n\n' + BODY in activated
        assert 'Bundled resources:\n  references/\n    file.md\n' in activated
        assert RESOURCE not in json.dumps(final) and HIDDEN not in json.dumps(final)
        assert json.loads(denied)['error']['type'] == 'PERMISSION_DENIED'


def check_named_and_disabled():
    call = tool('denied', 'activate_skill', '{"name":"guide"}')
    with Ask(['--skills=guide'], files=FILES, turns=[[call], ['Finished.']], start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.stdout, ask.stderr)
        first, final = ask.requests
        assert 'activate_skill' in names(first) and 'search_skills' in names(first)
        sys = first['messages'][0]['content']
        assert '<available_skills>' not in sys and '<preloaded_skills>' in sys and BODY in sys
        assert json.loads(final['messages'][-1]['content'])['error']['type'] == 'PERMISSION_DENIED'
    with Ask(['--skills=none'], files=FILES, question='Use /guide now.', start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.stdout, ask.stderr)
        first, = ask.requests
        assert not any(name in names(first) for name in ('activate_skill', 'search_skills'))
        assert BODY not in json.dumps(first) and '<available_skills>' not in json.dumps(first)


def check_resource_links_are_not_exposed():
    with TemporaryDirectory(prefix='skill-resource-') as tmp:
        home = Path(tmp).resolve()
        source = home / '.skills' / 'guide'
        source.mkdir(parents=True)
        (source / 'SKILL.md').write_text(FILES[ROOT + 'guide/SKILL.md'])
        secret = home / 'secret.md'
        secret.write_text('OUTSIDE-BUNDLE-CANARY')
        refs = source / 'references'
        refs.mkdir()
        (refs / 'local.md').write_text(RESOURCE)
        (refs / 'escape.md').symlink_to(secret)
        call = tool('activate', 'activate_skill', '{"name":"guide"}')
        with Ask(['--skills=all'], env={'HOME': str(home)}, turns=[[call], ['Finished.']],
                 start=0, gap=0) as ask:
            assert ask.finish() == 0, (ask.stdout, ask.stderr)
            result = next(row['content'] for row in ask.requests[1]['messages']
                          if row.get('tool_call_id') == 'activate')
            assert 'local.md' in result and 'escape.md' not in result
            assert RESOURCE not in result and 'OUTSIDE-BUNDLE-CANARY' not in result


def check_chat_runtime():
    turns = [dict(calls=[('s1', 'search_skills', {'query': 'practice'}),
                         ('a1', 'activate_skill', {'name': 'guide'})]),
             ['SKILL-CHAT-DONE'], ['SKILL-NEXT-DONE']]
    with Chat(('--skills=all', '--tools=none'), files=FILES, turns=turns) as chat:
        chat.send('Use /guide now.\r')
        chat.expect('SKILL-CHAT-DONE')
        chat.expect_idle()
        chat.send('Now continue.\r')
        chat.expect('SKILL-NEXT-DONE')
        chat.expect_idle()
        assert chat.quit() == 0
        first, second, later = chat.requests
        assert {'activate_skill', 'search_skills'} <= set(names(first))
        assert any('<available_skills>' in row['content'] for row in first['messages'] if row['role'] == 'system')
        first_user = next(row for row in first['messages'] if row['role'] == 'user')
        assert BODY in first_user['content'] and first_user['content'].endswith('Use /guide now.')
        reply = next(row for row in second['messages'] if row.get('tool_call_id') == 'a1')
        assert BODY in reply['content'] and 'Bundled resources:' in reply['content']
        later_users = [row['content'] for row in later['messages'] if row['role'] == 'user']
        assert sum(BODY in text for text in later_users) == 1, later_users
        assert later_users[-1].endswith('Now continue.') and BODY not in later_users[-1]


if __name__ == '__main__':
    check_runtime()
    check_named_and_disabled()
    check_resource_links_are_not_exposed()
    check_chat_runtime()
