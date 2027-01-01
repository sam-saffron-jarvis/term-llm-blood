#!/usr/bin/env python3
"""Run actual installed-policy and worker-boundary cases on a disposable peer."""

import json
from pathlib import Path
import sys

from recovery_fixture import watch_effect
from web_agent_fixture import receipt, tool_call, tool_names
from web_delegation_fixture import (CHILD_AGENT, CHILD_MODEL, Fixture, PARENT_AGENT, PARENT_MODEL,
                         SPAWN_ARGS, SPAWN_ID, SPAWN_PROMPT)
from test_web_agent_controls import PROMPT, events, finish, start, text_of, until_prompt
from test_web_delegation_controls import END, PROGRESS, consent


def replace(path, before, after):
    value = path.read_text()
    assert value.count(before) == 1, before
    path.write_text(value.replace(before, after))


def blocked(binary, case, *, extra=None, policy=None, disabled=False, forbidden=None):
    args = {**SPAWN_ARGS, **(extra or {})}
    answer = 'Policy prevented the requested operation.'

    def peer(body, index):
        if index == 0:
            assert body['model'] == PARENT_MODEL
            assert ('spawn_agent' in tool_names(body)) is not disabled, case
            return tool_call(SPAWN_ID, 'spawn_agent', args)
        if index == 1 and forbidden:
            assert body['model'] == CHILD_MODEL and tool_names(body) == {'read_file'}, case
            return tool_call('forbidden', *forbidden)
        assert index == (2 if forbidden else 1) and body['model'] == PARENT_MODEL, case
        result = json.loads(receipt(body['messages'], SPAWN_ID, 'spawn_agent', args))
        assert result.get('error') and not result.get('output'), case
        assert result['status'] == ('failed' if forbidden else 'rejected'), case
        return answer

    with Fixture(reply=peer, parent_read=False) as fx:
        parent = fx.bundle / 'agent.yaml'
        child = fx.child_bundle / 'agent.yaml'
        if policy:
            policy(fx.config, parent, child)
        if forbidden:
            # Parent allows grep, child preference removes grep, parent lacks glob.
            # Neither a manifest nor a preference can add shell or recursion.
            replace(parent, '["read_file", "spawn_agent"]', '[read_file, grep, spawn_agent]')
            replace(child, '[read_file]', '[read_file, grep, glob, write_file, shell, spawn_agent]')
            replace(fx.config, '      max_turns: 3', '      max_turns: 3\n      tools_disabled: [grep]')
        with fx.serve(binary) as server, watch_effect(fx.child_path, opens=True) as hits:
            with start(server, SPAWN_PROMPT, agent=fx.agent, token=fx.token) as (_, response):
                stream = events(response)
                if forbidden:
                    prompt = until_prompt(stream)
                    assert prompt['operation'] == 'spawn_agent' and fx.posts == 1, case
                    consent(server, response.headers['X-Session-ID'], response.headers['X-Response-ID'],
                            prompt, allow=True)
                rows = finish(stream, 'response.failed' if disabled else 'response.completed')
            assert not hits() and not any(row['type'] == PROMPT for row in rows), case
            assert any(row['type'] == PROGRESS for row in rows) == bool(forbidden), case
            assert fx.posts == (1 if disabled else 3 if forbidden else 2), case
            assert text_of(rows) == ('' if disabled else answer), case
            if not disabled:
                end, = (row for row in rows if row['type'] == END)
                assert end['call_id'] == SPAWN_ID and end['success'] is False, case
        fx.assert_clean()


def single_attempt(binary):
    """Even a new tool ID cannot reuse approval or restart the child."""
    args = {**SPAWN_ARGS, 'prompt': 'Summarize your role without reading any files.'}

    def peer(body, index):
        if index == 0:
            return tool_call(SPAWN_ID, 'spawn_agent', args)
        if index == 1:
            assert body['model'] == CHILD_MODEL
            return 'I verify scoped repository evidence.'
        assert body['model'] == PARENT_MODEL
        result = json.loads(receipt(body['messages'], SPAWN_ID, 'spawn_agent', args))
        assert result['status'] == 'completed' and result['output'] == 'I verify scoped repository evidence.'
        if index == 2:
            return tool_call('second-launch', 'spawn_agent', args)
        assert index == 3
        refused = json.loads(receipt(body['messages'], 'second-launch', 'spawn_agent', args))
        assert refused['status'] == 'rejected' and not refused.get('output')
        return 'Only one worker ran.'

    with Fixture(reply=peer, parent_read=False) as fx, fx.serve(binary) as server:
        with start(server, SPAWN_PROMPT, agent=fx.agent, token=fx.token) as (_, response):
            stream = events(response)
            prompt = until_prompt(stream)
            assert prompt['operation'] == 'spawn_agent' and fx.posts == 1
            consent(server, response.headers['X-Session-ID'], response.headers['X-Response-ID'],
                    prompt, allow=True)
            rows = finish(stream, 'response.completed')
        assert text_of(rows) == 'Only one worker ran.' and fx.posts == 4
        assert not any(row['type'] == PROMPT for row in rows)
        assert {row['call_id'] for row in rows if row['type'] == PROGRESS} == {SPAWN_ID}
        assert [(row['call_id'], row['success']) for row in rows if row['type'] == END] == [
            (SPAWN_ID, True), ('second-launch', False)]


def main(binary):
    assert Path(binary).is_absolute()
    def preference(field):
        return lambda config, *_: replace(config, '  preferences:\n',
                                         f'  preferences:\n    {PARENT_AGENT}:\n      {field}\n')

    blocked(binary, 'provider ceiling', policy=lambda config, *_:
            replace(config, f'[{PARENT_MODEL}, {CHILD_MODEL}]', f'[{PARENT_MODEL}]'))
    blocked(binary, 'parent ceiling', policy=lambda _, parent, child:
            replace(parent, f', "ollama:{CHILD_MODEL}"', ''))
    blocked(binary, 'child ceiling despite broader preference', policy=lambda _, parent, child:
            replace(child, f'["ollama:{CHILD_MODEL}"]', f'["ollama:{CHILD_MODEL}-other"]'))
    blocked(binary, 'child preference', policy=lambda config, *_:
            replace(config, f'["ollama:{CHILD_MODEL}"]', f'["ollama:{PARENT_MODEL}"]'))
    blocked(binary, 'no selected child reader', policy=lambda config, *_:
            replace(config, '      max_turns: 3', '      max_turns: 3\n      tools_disabled: [read_file]'))
    for pref in ('spawn_max_depth: 0', 'spawn_max_parallel: 0', 'tools_disabled: [spawn_agent]',
                 f'spawn_allowed_agents: [{CHILD_AGENT}-other]'):
        blocked(binary, pref, disabled=True, policy=preference(pref))
    for extra in ({'model': f'ollama:{PARENT_MODEL}'}, {'agent_name': PARENT_AGENT},
                  {'wait': False}, {'cwd': '..'}):
        blocked(binary, str(extra), extra=extra)
    blocked(binary, 'installed one-turn cap despite larger preference',
            policy=lambda config, parent, child: replace(child, 'max_turns: 4', 'max_turns: 1'),
            forbidden=('read_file', {'path': 'delegated-evidence.txt'}))
    for name, args in (('spawn_agent', SPAWN_ARGS), ('write_file', {'path': 'delegated-evidence.txt', 'content': 'no'}),
                       ('glob', {'pattern': '*'}), ('grep', {'pattern': 'evidence'}),
                       ('read_file', {'path': '../outside.txt'})):
        blocked(binary, name, forbidden=(name, args))
    single_attempt(binary)
    print('Delegation policy: model and agent ceilings, preferences, route assertions and child scope passed')


if __name__ == '__main__':
    main(sys.argv[1])
