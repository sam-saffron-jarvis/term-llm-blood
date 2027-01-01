#!/usr/bin/env python3
"""Reject malformed Go spawn config before talking to a provider."""

from ask_driver import Ask


base = '.config/term-llm/agents/dispatch'
for setting in ('agent_models: [fast]', 'agent_models: {codebase: [fast]}'):
    files = {
        f'{base}/agent.yaml': f'name: dispatch\nspawn: {{{setting}}}\n',
        f'{base}/system.md': 'Synthetic spawn policy test.',
    }
    with Ask(args=('@dispatch', '--tools=none'), files=files, turns=[['unexpected']]) as ask:
        assert ask.finish(10) != 0, (setting, ask.stdout, ask.stderr)
        assert not ask.requests, (setting, ask.requests)

print('OK: malformed spawn model overrides never reach the provider')
