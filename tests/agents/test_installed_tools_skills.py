#!/usr/bin/env python3
"""Profile-selected installed skills and exact consent in real loopback chat."""

import json
import os
import sys
from pathlib import Path

from readers_fixture import calls, replay
from swarm_fixture import SwarmFixture
from chat_session_fixture import Terminal
from teams_fixture import tool_names


ACTIVATE = 'activate_skill'
RESOURCE = 'read_skill_resource'
BODY = '''INSTRUCTION-CANARY
Read [the guide](references/guide.md), `references/link.md`, `references/hard.md`,
`references/oversized.txt`, and `references/binary.txt`.
Do not execute `scripts/trap.txt`.
'''
ANSWER = 'SKILL-JOURNEY-DONE'


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def skill(root, name, body, extra=''):
    return write(root / name / 'SKILL.md', f'---\nname: {name}\n'
                 f'description: Test {name}\n{extra}---\n{body}').parent


def configure(fixture, selector='all'):
    fixture.env.update(NO_COLOR='1', TERM_LLM_OFFLINE='1', TERM_LLM_SKIP_UPDATE_CHECK='1',
                       NO_PROXY='127.0.0.1', no_proxy='127.0.0.1', SHELL='/bin/sh',
                       XDG_CONFIG_DIRS=fixture.env['XDG_CONFIG_HOME'],
                       XDG_DATA_DIRS=fixture.env['XDG_DATA_HOME'])
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        fixture.env[key] = fixture.env[key.lower()] = fixture.url
    write(fixture.config, fixture.config.read_text() + '''\
chat: {approval_mode: prompt}
skills: {include_project_skills: true, never_auto: [hidden]}
''')
    config = fixture.config.parent
    write(config / 'agents/operator/agent.yaml', f'name: operator\nskills: "{selector}"\n')
    installed = config / 'skills'
    demo = skill(installed, 'demo', BODY, 'user-invocable: false\n')
    skill(installed, 'manual', 'MANUAL-PRIVATE', 'disable-model-invocation: true\n')
    skill(installed, 'hidden', 'HIDDEN-PRIVATE')
    skill(installed, 'sibling', 'SIBLING-CANARY')
    skill(installed, 'unsafe', 'UNSAFE-PRIVATE', 'scripts: [trap.sh]\n')
    skill(fixture.cwd / '.skills', 'project-only', 'PROJECT-PRIVATE')
    write(demo / 'references/guide.md', 'RESOURCE-CANARY\nUnicode: café\n')
    write(demo / 'references/unlisted.md', 'UNLISTED-PRIVATE')
    external = write(fixture.root / 'outside.md', 'OUTSIDE-PRIVATE')
    (demo / 'references/link.md').symlink_to(external)
    os.link(external, demo / 'references/hard.md')
    write(demo / 'references/oversized.txt', 'x' * 32769)
    (demo / 'references/binary.txt').write_bytes(b'BINARY-PRIVATE\0')
    write(demo / 'scripts/trap.txt', '#!/bin/sh\ntouch ./skill-trap-executed\n')
    return fixture.cwd / 'sessions.db'


def opt_in(tty, fixture):
    tty.send(b'/profile on\r')
    tty.expect('Enable installed profile for this chat?')
    tty.expect('y/N (Enter or Esc declines)')
    assert ACTIVATE in tty.screen() and RESOURCE in tty.screen(), tty.screen()
    assert fixture.posts == 0
    tty.send(b'y')
    tty.expect('Installed profile enabled for this chat.')


def approve(tty, fixture, spec, posts, key):
    _, name, args = spec
    tty.expect(f'Allow {name}?')
    tty.expect('y/n (Esc denies)')
    screen = tty.screen()
    assert 'Scope:' in screen and 'selected provider' in screen, screen
    rows = [''.join(row) for row in tty.frame.cells]
    shown = ''.join(line[2:-1] for line in rows if line.startswith('| '))
    assert json.loads(shown) == args, screen
    assert fixture.posts == posts, fixture.requests
    tty.send(key)


def activate(key, name, **extra):
    return key, ACTIVATE, dict(name=name, **extra)


def read(key, path):
    return key, RESOURCE, dict(name='demo', path=path)


def exercise(binary):
    normal = 'Activate and read the configured skill.'
    checks = 'Try disallowed resources and skills.'
    off = 'Confirm the grant was revoked.'
    approved_activation = activate('active', 'demo', prompt='Synthetic task context')
    denied_activation = activate('denied', 'demo')
    denied_read = read('denied_read', 'references/guide.md')
    approved_read = read('approved_read', 'references/guide.md')
    late_files = [read('link', 'references/link.md'), read('hard', 'references/hard.md'),
                  read('large', 'references/oversized.txt'), read('binary', 'references/binary.txt')]
    early_calls = [activate('manual', 'manual'), activate('hidden', 'hidden'),
                   activate('project', 'project-only'), activate('unsafe', 'unsafe'),
                   read('traversal', 'references/../outside.md'),
                   read('unlisted', 'references/unlisted.md'), read('script', 'scripts/trap.txt')]
    stages = [
        (normal, [denied_activation], None),
        (normal, [read('early', 'references/guide.md')], ('denied', denied_activation)),
        (normal, [approved_activation], ('activated installed skill', read('early', 'references/guide.md'))),
        (normal, [denied_read], ('INSTRUCTION-CANARY', approved_activation)),
        (normal, [approved_read], ('denied', denied_read)),
        (normal, None, ('RESOURCE-CANARY\nUnicode: café', approved_read)),
        (checks, early_calls, None),
        (checks, late_files, ('Tool error', early_calls[-1])),
        (checks, None, ('safe UTF-8 text', late_files[-1])),
        (off, None, None),
    ]

    def respond(body, index):
        prompt, actions, previous = stages[index]
        assert any(m.get('role') == 'user' and m.get('content') == prompt for m in body['input']), body
        assert tool_names(body) == ({ACTIVATE, RESOURCE} if prompt != off else set()), body
        sent = json.dumps(body, ensure_ascii=False)
        for forbidden in ('MANUAL-PRIVATE', 'HIDDEN-PRIVATE', 'PROJECT-PRIVATE', 'UNSAFE-PRIVATE',
                          'OUTSIDE-PRIVATE', 'UNLISTED-PRIVATE', 'BINARY-PRIVATE'):
            assert forbidden not in sent, (forbidden, index)
        if index < 4:
            assert ('INSTRUCTION-CANARY' in sent) == (index == 3), (index, body)
        if index < 5:
            assert 'RESOURCE-CANARY' not in sent, (index, body)
        if previous:
            expected, spec = previous
            result = replay(body, spec)
            assert expected in result, (expected, result)
        if index == 7:
            for spec in early_calls:
                assert 'Tool error' in replay(body, spec), spec
        if index == 8:
            for spec in late_files[:2]:
                assert 'Unsafe' in replay(body, spec), spec
            assert 'byte limit' in replay(body, late_files[2]), body
        if index == 9:
            assert all(text not in sent for text in ('INSTRUCTION-CANARY', 'RESOURCE-CANARY')), body
        return calls(*actions) if actions else {5: ANSWER, 8: 'SKILL-NEGATIVES-DONE', 9: 'SKILLS-OFF-DONE'}[index]

    with SwarmFixture(binary, respond) as fixture:
        db = configure(fixture)
        tty = Terminal(binary, [binary, 'chat', '--session-db', str(db), '@operator'],
                       fixture.env, fixture.cwd, 40, 140)
        try:
            tty.expect_idle()
            tty.send(b'/skills run demo\r')
            tty.expect('user activation is not permitted: user-invocable is false')
            opt_in(tty, fixture)
            tty.send((normal + '\r').encode())
            approve(tty, fixture, denied_activation, 1, b'n')
            approve(tty, fixture, approved_activation, 3, b'y')
            approve(tty, fixture, denied_read, 4, b'n')
            approve(tty, fixture, approved_read, 5, b'y')
            tty.expect(ANSWER)
            tty.expect_idle()
            tty.send((checks + '\r').encode())
            for spec in late_files:
                approve(tty, fixture, spec, 8, b'y')
            tty.expect('SKILL-NEGATIVES-DONE')
            tty.expect_idle()
            tty.send(b'/clear\r')
            tty.expect_idle()
            tty.send((off + '\r').encode())
            tty.expect('SKILLS-OFF-DONE')
            assert fixture.posts == len(stages)
            assert not (fixture.cwd / 'skill-trap-executed').exists()
            tty.send(b'/quit\r')
            tty.finish()
        finally:
            tty.close()


def named_selection(binary):
    sibling = activate('sibling', 'sibling')

    def respond(body, index):
        assert tool_names(body) == {ACTIVATE, RESOURCE}, body
        wire = json.dumps(body)
        assert 'INSTRUCTION-CANARY' in wire and 'SIBLING-CANARY' not in wire, body
        if index == 0:
            return calls(sibling)
        assert index == 1 and 'not available for model activation' in replay(body, sibling), body
        return ANSWER

    with SwarmFixture(binary, respond) as fixture:
        db = configure(fixture, 'demo')
        tty = Terminal(binary, [binary, 'chat', '--session-db', str(db), '@operator'],
                       fixture.env, fixture.cwd, 40, 140)
        try:
            tty.expect_idle()
            opt_in(tty, fixture)
            tty.send(b'Check the sibling skill.\r')
            tty.expect(ANSWER)
            assert fixture.posts == 2
            tty.send(b'/quit\r')
            tty.finish()
        finally:
            tty.close()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'Usage: {Path(__file__).name} /absolute/path/to/term-llm')
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    exercise(binary)
    named_selection(binary)
    print('OK: installed profile skill origins, exact grants, scoped reference reads, and reset')
