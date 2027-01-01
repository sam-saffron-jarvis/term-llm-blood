"""Synthetic installed profile, real PTY, and loopback Responses peer for installed tools."""

from contextlib import contextmanager
from functools import partial
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from readers_fixture import Transcript
import swarm_fixture
from swarm_fixture import MODEL, SwarmFixture
from chat_session_fixture import Terminal
from profile_tools_fixture import STARTUP_PROMPT, put


PROFILE = 'fixture-observer'
SYSTEM = 'Synthetic installed observer profile instructions.'
TOOL = 'fixture_echo'
SCRIPT = 'scripts/echo.py'
DESCRIPTION = 'Echo the approved synthetic input.'
INHERITED_ENV = 'INHERITED_CANARY'
DECLARED_ENV = 'DECLARED_CANARY'
DECLARED_VALUE = 'fixture-declared'
SCHEMA = {
    'type': 'object',
    'properties': {'text': {'type': 'string'}, 'count': {'type': 'integer'}},
    'required': ['text'],
    'additionalProperties': False,
}
SCRIPT_BODY = f'''#!/usr/bin/python3
import json
import os
from pathlib import Path
import sys

args = json.load(sys.stdin)
with Path(__file__).with_name('echo-runs.jsonl').open('a', encoding='utf-8') as log:
    print(json.dumps(args), file=log)
print(json.dumps({{'args': args, 'declared': os.getenv({DECLARED_ENV!r}),
                  'inherited': os.getenv({INHERITED_ENV!r})}}))
'''
PROFILE_ENABLED = 'Installed profile enabled for this chat.'


def install_profile(bundle, *, delegate=False, enabled=None):
    """Install standard Go YAML and a fixture-only stdin JSON script, no memory."""
    if enabled is None:
        enabled = ('read_file', 'spawn_agent') if delegate else ('read_file',)
    tools = dict(enabled=enabled, custom=[dict(
        name=TOOL, description=DESCRIPTION, script=SCRIPT, call='json', input=SCHEMA,
        timeout_seconds=3, env={DECLARED_ENV: DECLARED_VALUE},
    )])
    spawn = 'spawn: {max_parallel: 2}\n' if delegate else ''
    bundle.mkdir(mode=0o700, exist_ok=True)
    put(bundle / 'agent.yaml', f'''\
name: {bundle.name}
description: Ordinary synthetic installed profile
max_turns: 24
{spawn}tools: {json.dumps(tools)}
''')
    put(bundle / 'system.md', SYSTEM + '\n')
    script = bundle / SCRIPT
    script.parent.mkdir(mode=0o700, exist_ok=True)
    put(script, SCRIPT_BODY)
    script.chmod(0o700)
    return script.with_name('echo-runs.jsonl')


class InstalledToolsFixture(SwarmFixture):
    """Use no host settings and keep even temporary fixtures within the stage."""

    def __init__(self, binary, reply, *, delegate=False, enabled=None, config_extra=''):
        super().__init__(binary, reply)
        self.delegate = delegate
        self.enabled = (('read_file', 'spawn_agent') if delegate else ('read_file',)) if enabled is None else enabled
        self.config_extra = config_extra

    def __enter__(self):
        stage = Path(__file__).resolve().parents[2]
        local_temp = SimpleNamespace(TemporaryDirectory=partial(tempfile.TemporaryDirectory, dir=stage))
        with patch.object(swarm_fixture, 'tempfile', local_temp):
            super().__enter__()
        try:
            self.home = self.root
            self.db = self.cwd / 'sessions.db'
            self.env.update(NO_COLOR='1', TZ='UTC', SHELL='/bin/sh', TERM_LLM_OFFLINE='1',
                            TERM_LLM_SKIP_UPDATE_CHECK='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                            XDG_CONFIG_DIRS=self.env['XDG_CONFIG_HOME'],
                            XDG_DATA_DIRS=self.env['XDG_DATA_HOME'])
            self.env[INHERITED_ENV] = 'fixture-inherited-only'
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
                self.env[key] = self.env[key.lower()] = self.url
            self.env['OLLAMA_HOST'] = self.url
            put(self.config, f'''\
default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    model: {MODEL}
    allowed_models: [{MODEL.removesuffix('-medium')}]
  ollama:
    type: ollama
    model: never-contact-this-route
    base_url: {self.url}
proxy:
  url: {self.url}
  token: {self.token}
  providers: [chatgpt]
chat:
  approval_mode: prompt
skills:
  enabled: false
agents:
  preferences:
    developer:
      provider: chatgpt
      model: {MODEL}
      allowed_models: ["chatgpt:*"]
{self.config_extra}''')
            agents = self.config.parent / 'agents'
            agents.mkdir(mode=0o700)
            self.bundle = agents / PROFILE
            self.journal = install_profile(self.bundle, delegate=self.delegate, enabled=self.enabled)
            return self
        except BaseException as exc:
            super().__exit__(type(exc), exc, exc.__traceback__)
            raise

    @contextmanager
    def launch(self, *flags, agent=PROFILE, rows=44, cols=166):
        argv = [self.binary, 'chat', '--session-db', str(self.db), *map(str, flags)]
        if agent is not None:
            argv.append('@' + agent)
        tty = Terminal(self.binary, argv, self.env, self.cwd, rows, cols)
        tty.frame = Transcript(rows, cols)
        try:
            yield tty
            tty.finish()
        except AssertionError as exc:
            with self._changed:
                errors = tuple(self._errors)
            if errors:
                raise AssertionError(('loopback peer rejected traffic', errors)) from exc
            raise
        finally:
            tty.close()

    def wait_request(self, index, timeout=6):
        with self._changed:
            if not self._changed.wait_for(lambda: len(self._requests) > index, timeout):
                raise AssertionError((f'expected POST {index}', self._posts, self._errors))
            return self.requests[index]

    def invocations(self):
        if not self.journal.exists():
            return []
        return [json.loads(line) for line in self.journal.read_text(encoding='utf-8').splitlines()]


def send(tty, text):
    tty.send((text + '\r').encode())


def enable_profile(tty, fixture):
    tty.expect_idle(timeout=5)
    assert STARTUP_PROMPT not in tty.screen(), 'ordinary profile gained a startup prompt'
    send(tty, '/profile on')
    # The disclosure and the pre-response quiet barrier are checked before
    # sending its approval. Capability opt-in alone may not run any tool.
    tty.expect('Enable installed profile for this chat?', timeout=5)
    tty.expect('y/N (Enter or Esc declines)', timeout=3)
    modal = tty.screen()
    for name in (*fixture.enabled, TOOL):
        assert name in modal, modal
    assert fixture.posts == 0 and not fixture.invocations()
    tty.send(b'y')
    tty.expect(PROFILE_ENABLED, timeout=5)
    tty.expect_idle(timeout=5)
    assert fixture.posts == 0 and not fixture.invocations()
