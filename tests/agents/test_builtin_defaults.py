#!/usr/bin/env python3
"""Bundled built-in default prompts reach the Ollama wire; explicit input wins."""
from ask_driver import Ask
from developer_context_fixture import authored_user

BUNDLED = {
    'reviewer': (
        'Review the current uncommitted changes',
        (
            'You are an expert code reviewer for the',
            'Provide thorough, actionable code reviews that help improve code quality.',
        ),
    ),
    'active-review': (
        'Review uncommitted changes and fix any issues found',
        (
            'You are an autonomous orchestrator that reviews code and implements fixes without user intervention.',
            'Execute a complete review-and-fix cycle automatically:',
        ),
    ),
}


def one_request(args, question=None, stdin=None):
    with Ask(args=args, turns=[['DEFAULT-OK']], question=question, stdin=stdin,
             start=.02, gap=.01) as fixture:
        assert fixture.finish() == 0, (fixture.stdout, fixture.stderr)
        assert fixture.stderr == b'', fixture.stderr
        assert b'DEFAULT-OK' in fixture.stdout, fixture.stdout
        assert len(fixture.requests) == 1, fixture.requests
        return fixture.requests[0]


def messages(request, name):
    entries = request.get('messages')
    assert isinstance(entries, list) and len(entries) == 2, (name, entries)
    system, user = entries
    assert system.get('role') == 'system', (name, entries)
    assert user.get('role') == 'user', (name, entries)
    return system['content'], authored_user(user['content'])


def check_bundled_system(system, name, markers):
    for marker in markers:
        assert marker in system, (name, marker, system[:500])


def check_defaults():
    for name, (default, markers) in BUNDLED.items():
        request = one_request(['@' + name])
        system, user = messages(request, name)
        assert user == default, (name, user)
        assert default not in system, (name, system[:500])
        check_bundled_system(system, name, markers)


def check_explicit_overrides():
    for name, (default, markers) in BUNDLED.items():
        explicit = 'Explicit review request for ' + name
        request = one_request(['@' + name], question=explicit)
        system, user = messages(request, name)
        assert user == explicit, (name, user)
        assert default not in user, (name, user)
        check_bundled_system(system, name, markers)

        piped = 'Piped review instruction for ' + name
        request = one_request(['@' + name], stdin=piped + '\n')
        system, user = messages(request, name)
        expected = '<<<<< STDIN >>>>>\n' + piped + '\n<<<<< END STDIN >>>>>\n\n'
        assert user == expected, (name, user)
        assert default not in user, (name, user)
        check_bundled_system(system, name, markers)


if __name__ == '__main__':
    check_defaults()
    check_explicit_overrides()
    print('ok: embedded reviewer and active-review defaults reach Ollama; explicit and piped prompts win')
