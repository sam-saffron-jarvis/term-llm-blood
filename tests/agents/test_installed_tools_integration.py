#!/usr/bin/env python3
"""Exercise a mixed tool batch and launch ceilings on an installed profile."""

import json
from pathlib import Path
import sys

from background_fixture import approve_route, calls, replay, tool_names
from installed_tools_fixture import InstalledToolsFixture, TOOL, enable_profile, send
from test_installed_tools_journey import DELEGATION
from test_installed_tools_skills import skill, write


def configure(fx):
    fx.config.write_text(fx.config.read_text().replace('enabled: false', 'enabled: true'))
    with (fx.bundle / 'agent.yaml').open('a') as out:
        out.write('skills: all\n')
    root = skill(fx.config.parent / 'skills', 'manual', 'instruction-marker `references/check.md`')
    write(root / 'references/check.md', 'resource-marker')
    write(fx.cwd / 'check.txt', 'workspace-marker')


def mixed(binary):
    activate = ('start', 'activate_skill', dict(name='manual'))
    resource = ('ref', 'read_skill_resource', dict(name='manual', path='references/check.md'))
    echo = ('echo', TOOL, dict(text='mixed-script-marker'))
    read = ('read', 'read_file', dict(path='check.txt'))

    def reply(body, index):
        if index == 2:
            assert not tool_names(body), body
            wire = json.dumps(body)
            for marker in ('instruction-marker', 'resource-marker', 'mixed-script-marker', 'workspace-marker'):
                assert marker not in wire, marker
            return 'ALL-OFF'
        assert tool_names(body) == {'read_file', TOOL, activate[1], resource[1]} | DELEGATION
        if index == 0:
            assert 'resource-marker' not in json.dumps(body)
            return calls(activate, resource, echo, read)
        assert index == 1
        assert 'instruction-marker' in replay(body, activate)
        assert 'resource-marker' in replay(body, resource)
        assert json.loads(replay(body, echo))['args'] == echo[2]
        assert 'workspace-marker' in replay(body, read)
        return 'MIXED-OK'

    with InstalledToolsFixture(binary, reply, delegate=True) as fx:
        configure(fx)
        with fx.launch() as tty:
            enable_profile(tty, fx)
            send(tty, 'Try four tools')
            for _, name, args in (activate, resource, echo):
                assert not fx.invocations()
                approve_route(tty, fx, name, args, 1)
            tty.expect('MIXED-OK')
            tty.expect_idle()
            assert fx.invocations() == [echo[2]]
            send(tty, '/profile off')
            tty.expect('Installed profile disabled for this chat.')
            tty.expect_idle()
            send(tty, 'Verify revocation')
            tty.expect('ALL-OFF')
            send(tty, '/quit')
            assert fx.posts == 3


def explicit(binary):
    def reply(body, index):
        # LocalToolRegistry adds manage_workspace for explicit path tools.
        assert tool_names(body) == ({'read_file', 'manage_workspace'} if index == 1 else set()), body
        assert 'instruction-marker' not in json.dumps(body)
        return 'LIMITS-OK'

    with InstalledToolsFixture(binary, reply) as fx:
        configure(fx)
        with fx.config.open('a') as out:
            out.write(f'    {fx.bundle.name}:\n      tools_disabled: [search_skills]\n')
        for flags in (('--tools=none', '--skills=all'), ('--tools=read_file', '--skills=none')):
            with fx.launch(*flags) as tty:
                tty.expect_idle()
                send(tty, '/profile on')
                tty.expect('Installed profile unavailable for this chat.')
                send(tty, 'Verify explicit selection')
                tty.expect('LIMITS-OK')
                send(tty, '/quit')
        assert fx.posts == 2 and not fx.invocations()


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not __debug__:
        raise SystemExit('usage: test_installed_tools_integration.py /absolute/path/to/term-llm')
    mixed(sys.argv[1])
    explicit(sys.argv[1])
    print('OK: one mixed batch, independent approvals, full revocation and explicit skill/tool limits')
