#!/usr/bin/env python3
"""Check the code-mode control schemas without depending on a cell runner."""

from ask_driver import Ask


with Ask(args=('--tools', 'spawn_script'), turns=[['Schema captured.']], gap=0) as s:
    assert s.finish() == 0, (s.text, s.stderr)
    functions = {t['function']['name']: t['function'] for t in s.requests[0]['tools']}
    wait = dict(type='integer', minimum=0, maximum=600,
                description='Wait budget in seconds; default 60; 0 polls without waiting')
    tokens = dict(type='integer', minimum=1, maximum=100000,
                  description='Visible text budget for this observation; default 10000')
    cell = dict(type='string', description='cell_id from a spawn_script receipt, for example s3k9x')
    expected = {
        'spawn_script': ('code', dict(
            code=dict(type='string', description="Async function body; use dynamic import('skill:activated-name')"),
            label=dict(type='string', maxLength=76, description=(
                'Optional user-visible description of the work. One line, at most 76 characters, '
                'no @. Invalid labels are ignored.')),
            max_wait=wait, max_output_tokens=tokens,
        )),
        'wait_script': ('cell_id', dict(cell_id=cell, max_wait=wait, max_output_tokens=tokens)),
        'cancel_script': ('cell_id', dict(cell_id=cell)),
    }
    for name, (required, properties) in expected.items():
        assert functions[name]['parameters'] == dict(
            type='object', properties=properties, required=[required], additionalProperties=False,
        ), functions[name]
    spawn_text = functions['spawn_script']['description']
    assert 'Prefer direct tools for single calls.' in spawn_text
    assert 'Object.keys(tools) lists admitted names only' in spawn_text
    assert "if (r.isError || r.timedOut) throw Error(r.text); text(r.text);" in spawn_text
    assert 'is not cancellation' in functions['wait_script']['description']
    assert 'Request or wait_script cancellation does not do this.' in functions['cancel_script']['description']
    assert '64 bridge requests/cell' in spawn_text

with Ask(args=('--tools', 'spawn_script,shell'), turns=[['Bridge schema captured.']], gap=0) as s:
    assert s.finish() == 0, (s.text, s.stderr)
    functions = {t['function']['name']: t['function'] for t in s.requests[0]['tools']}
    assert 'shell' in functions  # Bridge admission does not hide direct tools.
    spawn_text = functions['spawn_script']['description']
    assert '64 bridge requests/cell' in spawn_text
