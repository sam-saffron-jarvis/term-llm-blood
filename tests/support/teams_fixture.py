"""Disposable named chat profile, PTY, and threaded Responses peer."""

from contextlib import contextmanager
import json

from swarm_fixture import MODEL, SwarmFixture
from chat_session_fixture import Terminal
from profile_tools_fixture import AGENT, LOCAL_TOOLS, PLATFORM, STARTUP_PROMPT, SYSTEM, declarations, put


PROFILE_TOOLS = (*LOCAL_TOOLS, 'ask_user', 'view_image', 'inspect_media', 'show_media',
                 'image_generate', 'spawn_agent', 'spawn_script', 'session_search', 'session_read')


def tool(name, call_id, args):
    """Script a uniquely addressed Responses tool call; str args are sent verbatim."""
    if not isinstance(args, str):
        args = json.dumps(args, ensure_ascii=False, separators=(',', ':'))
    item = dict(type='function_call', id='item_' + call_id, call_id=call_id,
                name=name, arguments=args, status='completed')
    return [dict(type='response.output_item.done', output_index=0, item=item),
            dict(type='response.completed', response=dict(
                id='resp_' + call_id, status='completed', output=[item]))]


def tool_names(body):
    tools = body.get('tools', [])
    names = {entry['name'] for entry in tools if entry['type'] == 'function'}
    assert len(names) == len(tools), tools
    return names


def result(body, call_id):
    """Extract the actual tool output the next provider request received."""
    output, = (item for item in body['input'] if item.get('type') == 'function_call_output'
               and item.get('call_id') == call_id)
    return output['output']


class TeamsFixture(SwarmFixture):
    """Run interactive chat against a scripted loopback-only ChatGPT route.

    ``reply(body, index)`` runs concurrently. Classify workers by prompt/history
    or tool roster rather than assuming POST arrival order. ``requests`` and
    ``wait_request`` provide independent snapshots for assertions.
    """

    def __init__(self, binary, reply, *, max_parallel=6, max_swarm_parallel=50,
                 enabled=None, disabled=(), config_extra='', allowed_models=('gpt-6.2-sol',),
                 preferences=None):
        super().__init__(binary, reply)
        self.spawn = {key: value for key, value in (
            ('max_parallel', max_parallel), ('max_swarm_parallel', max_swarm_parallel),
        ) if value is not None}
        self.enabled = PROFILE_TOOLS if enabled is None else enabled
        self.disabled = disabled
        self.config_extra = config_extra
        self.allowed_models = allowed_models
        self.preferences = {'developer': dict(provider='ollama', model='fixture-alternate:9b',
                                             spawn_max_depth=2, allowed_models=['chatgpt:*'])}
        for name, overrides in (preferences or {}).items():
            self.preferences.setdefault(name, {}).update(overrides)

    def __enter__(self):
        super().__enter__()
        try:
            self._install()
        except BaseException as exc:
            super().__exit__(type(exc), exc, exc.__traceback__)
            raise
        return self

    def _install(self):
        self.home = self.root
        self.db = self.cwd / 'sessions.db'
        self.env.update(NO_COLOR='1', TZ='UTC', SHELL='/bin/sh', TERM_LLM_OFFLINE='1',
                        TERM_LLM_SKIP_UPDATE_CHECK='1', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                        XDG_CONFIG_DIRS=self.env['XDG_CONFIG_HOME'],
                        XDG_DATA_DIRS=self.env['XDG_DATA_HOME'])
        # Do not inherit any proxy/auth/config env. Catch unexpected HTTP routes
        # at the fake peer as well, including a mistaken developer preference.
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.env[key] = self.env[key.lower()] = self.url
        self.env['OLLAMA_HOST'] = self.url
        allow = '' if self.allowed_models is None else (
            f'    allowed_models: {json.dumps(self.allowed_models)}\n')
        put(self.config, f'''\
default_provider: chatgpt
providers:
  chatgpt:
    type: chatgpt
    model: {MODEL}
{allow}  ollama:
    type: ollama
    model: fixture-alternate:9b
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
  preferences: {json.dumps(self.preferences)}
{self.config_extra}
''')
        agents = self.config.parent / 'agents'
        agents.mkdir(mode=0o700)
        self.bundle = agents / AGENT
        self.bundle.mkdir(mode=0o700)
        # Same custom declarations as the profile tools fixture, but no executable memory scripts: teams
        # exchanges only synthetic worker prompts and receipts in these tests.
        put(self.bundle / 'agent.yaml', f'''\
name: {AGENT}
description: Synthetic team observatory
platform_messages: {{chat_developer_message: {json.dumps(PLATFORM)}}}
max_turns: 200
session_history: true
spawn: {json.dumps(self.spawn)}
tools:
  enabled: {json.dumps(self.enabled)}
  disabled: {json.dumps(self.disabled)}
  custom: {json.dumps(declarations())}
shell: {{auto_run: true, allow: ['*']}}
search: true
memory: {{insights_expansion: true}}
project_instructions: 'false'
''')
        put(self.bundle / 'system.md', SYSTEM + '\n')

    @contextmanager
    def launch(self, *flags, agent=AGENT, rows=30, cols=128):
        argv = [self.binary, 'chat', '--session-db', str(self.db), *map(str, flags)]
        if agent is not None:
            selector = str(agent)
            argv.append(selector if selector.startswith(('@', '/')) else '@' + selector)
        tty = Terminal(self.binary, argv, self.env, self.cwd, rows, cols)
        try:
            yield tty
            tty.finish()
        finally:
            tty.close()

    def wait_request(self, index, timeout=5):
        with self._changed:
            ready = self._changed.wait_for(lambda: len(self._requests) > index, timeout)
            if not ready:
                raise AssertionError(f'expected POST {index}; saw {self._posts} attempts: {self._errors}')
            return self.requests[index]
