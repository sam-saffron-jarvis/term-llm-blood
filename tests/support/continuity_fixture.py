"""Isolated real PTY and authenticated Responses loopback peer for continuity tests."""

import json
from pathlib import Path

from readers_fixture import calls, last_user, replay
from background_fixture import wire_route
from installed_tools_fixture import InstalledToolsFixture, send
from host_bridge_fixture import require_binary
from swarm_fixture import MODEL as DEFAULT_MODEL
from teams_fixture import tool_names
from profile_tools_fixture import put


PROFILE = 'fixture-continuity'
# Distinct from the configured default effort; resume must recover the profile route.
MODEL = 'gpt-6.2-sol-high'
SYSTEM = 'Synthetic survey profile: keep the selected observation separate from interpretations.'
DEVELOPER = 'Synthetic survey ordering: report the observation before its interpretation.'
CONFIRM = 'y/N (Enter or Esc declines)'


class ContinuityFixture(InstalledToolsFixture):
    """A fresh home/stores inside stage, with only synthetic loopback transport.

    reply(body, index) receives parsed Responses POSTs; return text, an SSE
    event list or (status, body). `requests` and `request_bytes` are snapshots.
    Passing `agent=None` to launch omits the profile selector on cold resume.
    """

    def __init__(self, binary, reply, *, enabled=('read_file',), config_extra=''):
        super().__init__(binary, reply, enabled=enabled, config_extra=config_extra)

    def __enter__(self):
        super().__enter__()
        try:
            self.bundle = self.install_profile(PROFILE, enabled=self.enabled)
            return self
        except BaseException as exc:
            super().__exit__(type(exc), exc, exc.__traceback__)
            raise

    def install_profile(self, name, *, enabled=('read_file',), model=MODEL,
                        system=SYSTEM, developer=DEVELOPER):
        bundle = self.config.parent / 'agents' / name
        bundle.mkdir(mode=0o700, exist_ok=True)
        put(bundle / 'agent.yaml', f'''\
name: {name}
description: Synthetic continuity installed profile
provider: chatgpt
model: {model}
max_turns: 32
platform_messages: {{chat_developer_message: {json.dumps(developer)}}}
tools: {{enabled: {json.dumps(enabled)}}}
''')
        put(bundle / 'system.md', system + '\n')
        return bundle

    def launch(self, *flags, agent=PROFILE, **kwargs):
        return super().launch(*flags, agent=agent, **kwargs)

    @property
    def request_bytes(self):
        """Actual HTTP Content-Length for each POST (raw wire body bytes)."""
        return [int(header['content-length']) for header in self.headers]

    def session_id(self, selector='#1'):
        proc = self.run('sessions', 'show', '--json', '--session-db', self.db, selector,
                        timeout=5)
        assert proc.returncode == 0, (proc.returncode, proc.stderr)
        saved = json.loads(proc.stdout)
        return saved['session']['id']


def enable_profile(tty, fixture, *, names=None):
    """Fresh per-process capability grant, distinct from saving context."""
    tty.expect_idle(timeout=5)
    posts = fixture.posts
    send(tty, '/profile on')
    tty.expect('Enable installed profile for this chat?', timeout=5)
    tty.expect(CONFIRM, timeout=3)
    screen = tty.screen()
    for name in fixture.enabled if names is None else names:
        assert name in screen, (name, screen)
    assert fixture.posts == posts
    tty.send(b'y')
    tty.expect('Installed profile enabled for this chat.', timeout=5)
    tty.expect_idle(timeout=5)
    assert fixture.posts == posts


def enable_continuity(tty, fixture):
    """Directly typed, locally confirmed operational persistence consent."""
    tty.expect_idle(timeout=5)
    posts = fixture.posts
    send(tty, '/continuity on')
    tty.expect('Enable operational continuity?', timeout=5)
    tty.expect(CONFIRM, timeout=3)
    disclosure = tty.screen()
    for text in ('private local companion', 'selected provider', 'No tools or grants are replayed'):
        assert text in disclosure, disclosure
    assert fixture.posts == posts
    tty.send(b'y')
    tty.expect('Continuity on; waiting for the first saved exchange.', timeout=5)
    tty.expect_idle(timeout=5)
    assert fixture.posts == posts
