#!/usr/bin/env python3
"""Code Mode uses the Go labels and identifies callbacks by the parent call."""

import json

from ask_driver import Ask, tool


with Ask(args=('--tools', 'spawn_script,read_file', '--yolo'), gap=0,
         files={'input.txt': 'safe fixture\n'}, turns=[
             [tool('cell-outer', 'spawn_script', json.dumps({
                 'label': 'Inspect fixture',
                 'code': 'return (await tools.read_file({path:"input.txt"})).text;',
             }))],
             ['Done reading.'],
         ]) as run:
    assert run.finish() == 0, (run.text, run.stderr)
    assert len(run.requests) == 2, run.requests
    displayed = run.text
    title = 'spawn_script(Inspect fixture)'
    callback = 'read_file[cell: cell-outer]'
    assert displayed.count(title) == displayed.count(callback) == 1, displayed
    assert displayed.index(title) < displayed.index(callback), displayed
    assert 'input.txt' not in displayed and 'safe fixture' not in displayed, displayed


with Ask(args=('--tools', 'spawn_script,read_file', '--yolo', '--json'), gap=0,
         files={'input.txt': 'safe fixture\n'}, turns=[
             [tool('outer', 'spawn_script', json.dumps({
                 'label': 'Inspect fixture',
                 'code': 'return (await tools.read_file({path:"input.txt"})).text;',
             }))],
             ['Done reading.'],
         ]) as run:
    assert run.finish() == 0, (run.text, run.stderr)
    events = [json.loads(line) for line in run.text.splitlines()]
    calls = [event for event in events if event['type'] in ('tool.started', 'tool.completed')]
    assert [(event['type'], event['name'], event['info']) for event in calls] == [
        ('tool.started', 'spawn_script', '(Inspect fixture)'),
        ('tool.started', 'read_file', '[cell: outer]'),
        ('tool.completed', 'read_file', '[cell: outer] (input.txt)'),
        ('tool.completed', 'spawn_script', '(Inspect fixture)'),
    ], calls
    assert calls[1]['call_id'] == calls[2]['call_id'] != 'outer'
    assert calls[2]['success'] is True
    audit, = json.loads(run.requests[1]['messages'][-1]['content'].rsplit('\n', 1)[1])['calls']
    assert audit['call_id'] == calls[1]['call_id'], (audit, calls)
