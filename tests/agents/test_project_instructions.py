#!/usr/bin/env python3
"""Go-compatible project instructions in CLI requests; only loopback SSE."""

from pathlib import Path
from unittest.mock import patch

import ask_driver
from ask_driver import Ask
from chat_driver import Chat

PROFILE = '.config/term-llm/agents/project-test'
USER_DOC = '.config/term-llm/AGENTS.md'
CWD = 'repo/nested/deeper'
SEP = '\n\n---\n\n'
SYSTEM = 'Profile system text.'
USER = 'User shared.\n\nUser matching.\nUser reset.'
ROOT = 'Repository root.\n[[[never-match]]]\nProject markers stay literal.'
NESTED = 'Nested override.'
LEAF = 'Leaf instructions.'


def profile(mode='true', tools='enabled: [read_file]', system=SYSTEM):
    return {
        f'{PROFILE}/agent.yaml': f'name: project-test\nagents_md: {mode}\ntools: {{{tools}}}\n',
        f'{PROFILE}/system.md': system,
    }


def git_files():
    # Minimal unborn repository, recognized by Git without any Git mutation.
    return {
        'repo/.git/HEAD': 'ref: refs/heads/main\n',
        'repo/.git/objects/.keep': '',
        'repo/.git/refs/heads/.keep': '',
    }


def hierarchy():
    return {
        **git_files(),
        USER_DOC: 'User shared.\n\n[[[never-match]]]\nUser excluded.\n'
                  '[[[ollama:fixture | another, !fixture-x]]]\nUser matching.\n'
                  '[[[]]]\nUser reset.\n',
        'AGENTS.md': 'Outside repo; do not read.',
        'repo/AGENTS.md': ROOT,
        'repo/nested/AGENTS.md': 'Shadowed by override.',
        'repo/nested/AGENTS.override.md': NESTED,
        f'{CWD}/AGENTS.md': LEAF,
        f'{CWD}/AGENTS.override.md': '',
        f'{CWD}/CLAUDE.md': 'Fallback ignored when the hierarchy is nonempty.',
    }


def request_system(request):
    values = [message['content'] for message in request['messages'] if message['role'] == 'system']
    assert len(values) == 1, request['messages']
    return values[0]


def ask_system(files, args=(), config_suffix=''):
    with Ask(['--approval=prompt', '@project-test', *args], files=files, cwd=CWD, config_suffix=config_suffix,
             start=0, gap=0, turns=[['Done']]) as ask:
        assert ask.finish(10) == 0, (ask.stdout, ask.stderr)
        assert len(ask.requests) == 1, ask.requests
        return request_system(ask.requests[0])


def check_parity():
    joined = SEP.join((SYSTEM, USER, ROOT, NESTED, LEAF))
    assert ask_system({**profile(), **hierarchy()}) == joined
    assert ask_system({**profile('auto'), **hierarchy()}) == SYSTEM
    assert ask_system({**profile('auto', 'enabled: [shell]'), **hierarchy()}, ['--tools=read_file']) == joined
    assert ask_system({**profile('false', 'enabled: [shell]'), **hierarchy()}) == SYSTEM
    assert ask_system({**profile(), **hierarchy()}, ['--system-message=Explicit system.']) == 'Explicit system.'

    # Nearest directory wins across different fallback names; CLAUDE precedes
    # copilot instructions only within a single directory.
    fallback = {**profile(system=''), **git_files(),
                'repo/CLAUDE.md': 'Farther fallback.',
                f'{CWD}/.github/copilot-instructions.md': 'Nearer fallback.',
                f'{CWD}/.cursor/rules': 'Lower priority fallback.'}
    assert ask_system(fallback, config_suffix='ask:\n  instructions: Config fallback.\n') == 'Nearer fallback.'
    fallback[f'{CWD}/CLAUDE.md'] = 'Nearest Claude fallback.'
    assert ask_system(fallback) == 'Nearest Claude fallback.'
    assert ask_system({**profile(), 'repo/AGENTS.md': ROOT, f'{CWD}/AGENTS.md': LEAF}) == SEP.join((SYSTEM, LEAF))

    # Fresh Go chat resolves the prompt before opening the fallback provider.
    # With no configured chat/agent pair the filter strips markers but keeps
    # every block; a profile pair provides the target immediately.
    unknown = USER.replace('User matching.', 'User excluded.\nUser matching.')
    pinned = profile()
    pinned[f'{PROFILE}/agent.yaml'] += 'provider: ollama\nmodel: fixture\n'
    for agent_files, expected in ((profile(), SEP.join((SYSTEM, unknown, ROOT, NESTED, LEAF))), (pinned, joined)):
        with Chat(args=('--approval=prompt', '@project-test'), files={**agent_files, **hierarchy()},
                  cwd=CWD, turns=[['Project instructions reply.']], gap=0) as chat:
            chat.send('Check project instructions.\r')
            chat.expect('Project instructions reply.')
            assert len(chat.requests) == 1, chat.requests
            assert request_system(chat.requests[0]) == expected


def check_regular_file_bound():
    # An over-limit override is skipped rather than truncating the document
    # or hiding the usable AGENTS.md at the same level.
    fixture = {**profile(), **git_files(), 'repo/AGENTS.md': ROOT,
               'repo/AGENTS.override.md': 'x' * (1024 * 1024 + 1)}
    assert ask_system(fixture) == SEP.join((SYSTEM, ROOT))


def check_relative_git_is_not_run():
    # A PATH containing '.' must not let the project run an executable
    # during prompt discovery. Go refuses the relative PATH hit (ErrDot).
    files = {**profile(), **git_files(), 'repo/AGENTS.md': ROOT,
             f'{CWD}/AGENTS.md': LEAF,
             f'{CWD}/git': '#!/bin/sh\nprintf ran > git-probe-marker\n'}
    popen = ask_driver.subprocess.Popen

    def launch(*args, **kwargs):
        (Path(kwargs['cwd']) / 'git').chmod(0o755)
        return popen(*args, **kwargs)

    with patch.object(ask_driver.subprocess, 'Popen', launch):
        with Ask(['--approval=prompt', '@project-test'], files=files, cwd=CWD,
                 env={'PATH': '.:/usr/bin:/bin'}, start=0, gap=0, turns=[['Done']]) as ask:
            assert ask.finish(10) == 0, ask.stderr
            assert not (ask.root / CWD / 'git-probe-marker').exists()
            assert request_system(ask.requests[0]) == SEP.join((SYSTEM, LEAF))


def check_invalid_mode_does_not_send_prompt():
    with Ask(['--approval=prompt', '@project-test'], files={**profile('TRUE'), **hierarchy()}, cwd=CWD) as ask:
        assert ask.finish(10) == 1, (ask.stdout, ask.stderr)
        assert b'invalid agents_md: "TRUE"' in ask.stderr, ask.stderr
        assert not ask.requests, ask.requests


if __name__ == '__main__':
    check_parity()
    check_invalid_mode_does_not_send_prompt()
    check_relative_git_is_not_run()
    check_regular_file_bound()
    print('OK: ask and chat use Go-style project instructions')
