#!/usr/bin/env python3
"""The ChatGPT Responses body matches Go. Run with ./term-llm as the argument."""

import json

from chatgpt_driver import GPT


PROMPT = 'Say hello'
DEFAULT = 'You are a helpful assistant.'
ENVELOPE = {'model', 'input', 'include', 'stream', 'store', 'reasoning'}


def message(role, content):
    return {'type': 'message', 'role': role, 'content': content}


def sent(*args, config='', model='gpt-6.2-sol-medium'):
    with GPT() as g:
        text = g.config.read_text().replace('gpt-6.2-sol-medium', model)
        g.config.write_text(text + config)
        result = g.run(*args)
        assert result.returncode == 0, (result.stdout, result.stderr)
        request, = g.requests
        return request


def check():
    assert sent('ask', PROMPT) == {
        'model': 'gpt-6.2-sol',
        'input': [message('developer', DEFAULT), message('user', PROMPT)],
        'include': ['reasoning.encrypted_content'],
        'reasoning': {'effort': 'medium', 'summary': 'auto'},
        'parallel_tool_calls': True,
        'stream': True,
        'store': False,
    }

    # The Codex backend accepts tool choice but not Chat Completions token or
    # usage controls (Go ChatGPTProvider.Stream builds an allowlisted request).
    request = sent('ask', '--tools', 'read_file', '--max-output-tokens', '17', PROMPT)
    assert request['parallel_tool_calls'] is True, request
    assert request['tool_choice'] == 'auto', request
    assert 'max_output_tokens' not in request and 'max_tokens' not in request, request
    assert 'temperature' not in request and 'stream_options' not in request, request

    # A model without an effort suffix still asks for reasoning summaries.
    request = sent('ask', PROMPT, model='gpt-6.2-sol')
    assert request['reasoning'] == {'summary': 'auto'}, request

    # Absent, empty and set instructions stay distinct, and flags still win.
    for config, args, system in (
        ('ask:\n  max_turns: 3\n', (), DEFAULT),
        ('ask:\n  instructions: ""\n', (), None),
        ('ask:\n  instructions: 1 rule only\n', (), '1 rule only'),
        ('ask:\n  instructions: configured\n', ('--system-message', 'flag wins'), 'flag wins'),
        ('', ('--system-message', ''), None),
    ):
        request = sent('ask', *args, PROMPT, config=config)
        expected = [message('developer', system)] if system else []
        assert request['input'] == expected + [message('user', PROMPT)], (config, args, request)
        assert 'instructions' not in request, request


def check_exec():
    # Go leaves parallel_tool_calls out of command suggestions.
    arguments = json.dumps({'suggestions': [{'command': 'true', 'explanation': 'no-op', 'likelihood': 1}]})
    call = dict(type='function_call', id='fc_exec', call_id='call_exec', name='suggest_commands',
                arguments=arguments, status='completed')
    with GPT() as g:
        g.turns = [[
            dict(type='response.output_item.done', output_index=0, item=call),
            dict(type='response.completed', response=dict(id='resp_exec', status='completed', output=[call])),
        ]]
        result = g.run('exec', '--print-only', '-n', '1', PROMPT)
        assert result.returncode == 0, (result.stdout, result.stderr)
        request, = g.requests
        assert set(request) == ENVELOPE | {'tools', 'tool_choice'}, request


if __name__ == '__main__':
    check()
    check_exec()
    print('OK: ChatGPT requests carry Go developer input, reasoning and parallel fields')
