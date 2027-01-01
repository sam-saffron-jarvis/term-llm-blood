"""Shared real PTY and synthetic, isolated loopback peer for B4b tests."""

import json
from pathlib import Path

from background_fixture import calls, has_result, last_user, replay, wire_route
from installed_tools_fixture import (B4AFixture, DECLARED_ENV, DECLARED_VALUE, DESCRIPTION, INHERITED_ENV,
                         MODEL, PROFILE, SCHEMA, SCRIPT, SYSTEM, TOOL, enable_profile, send)
from teams_fixture import tool_names
from profile_tools_fixture import STARTUP_PROMPT


CODE_TOOLS = ('spawn_script', 'wait_script', 'cancel_script')
CONSENT = 'Enable the Code Mode host bridge for this chat?'


class B4BFixture(B4AFixture):
    """Real installed profile declaring Code Mode in the existing tools list."""

    def __init__(self, binary, reply, *, enabled=('read_file',), delegate=False,
                 config_extra='', code=True):
        # Go profiles declare only the family head. The terminal disclosure
        # and provider must still show all three CODE_TOOLS separately.
        names = (*enabled, *(('spawn_agent',) if delegate else ()), *(('spawn_script',) if code else ()))
        super().__init__(binary, reply, enabled=tuple(dict.fromkeys(names)), delegate=delegate,
                         config_extra=config_extra)


def enable_code(tty, fixture, *, decision=b'y', custom=True):
    """Approve or decline the dedicated profile grant, without invoking inference."""
    tty.expect_idle(timeout=5)
    assert STARTUP_PROMPT not in tty.screen(), tty.screen()
    index = fixture.posts
    before = fixture.invocations()
    send(tty, '/profile code')
    tty.expect(CONSENT, timeout=5)
    tty.expect('y/N (Enter or Esc declines)', timeout=3)
    screen = tty.screen().rsplit(CONSENT, 1)[1]
    for name in CODE_TOOLS:
        assert name in screen, (name, screen)
    assert (TOOL in screen) == custom, screen
    if fixture.delegate:
        assert 'swarm.run' in screen, screen
    tty.read(.12)
    assert fixture.posts == index and fixture.invocations() == before
    tty.send(decision)
    outcome = 'enabled for this chat.' if decision in (b'y', b'Y') else 'declined.'
    tty.expect('Code Mode host bridge ' + outcome, timeout=5)
    tty.expect_idle(timeout=5)
    assert CONSENT not in tty.screen(), tty.screen()
    assert fixture.posts == index and fixture.invocations() == before
    return screen


def spawn(call_id, code, **options):
    return (call_id, 'spawn_script', {'code': code, **options})


def receipt(body, spec):
    output = replay(body, spec)
    matched = [item['type'] for item in body['input'] if item.get('call_id') == spec[0]]
    assert matched == ['function_call', 'function_call_output'], matched
    decoded = json.loads(output)
    assert isinstance(decoded, dict), decoded
    return decoded


def require_binary(argv):
    if len(argv) != 2 or not Path(argv[1]).is_absolute() or not __debug__:
        raise SystemExit(f'usage (assertions enabled): {Path(argv[0]).name} /absolute/path/to/term-llm')
    return Path(argv[1]).resolve(strict=True)
