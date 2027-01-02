#!/usr/bin/env python3
"""A chat slash command is local unless the whole swarm lifecycle is admitted."""

from chat_driver import Chat


with Chat(args=('--tools', 'spawn_script'), cols=120, rows=35, gap=0,
          turns=[['Ordinary reply.']]) as run:
    run.send('/swarm\r')
    run.expect('10 workers')
    assert not run.requests, run.requests

    run.send('/SWARM Review the fixture.\r')
    run.expect('No workers started.')
    assert not run.requests, run.requests

    run.send('An ordinary request.\r')
    run.expect('Ordinary reply.')
    assert len(run.requests) == 1, run.requests
    messages = run.requests[0]['messages']
    assert not any('/swarm' in str(message) for message in messages), messages
    assert messages[-1]['content'].endswith('An ordinary request.'), messages
    assert run.quit() == 0, run.text


with Chat(args=('@developer', '--yolo'), cols=120, rows=35, gap=0,
          turns=[['First reply.'], ['Second reply.']]) as run:
    invocation = '/swarm Review the synthetic fixture.'
    run.send(invocation + '\r')
    run.expect('First reply.')
    first = run.requests[0]['messages']
    wire = '\n'.join(str(message.get('content', '')) for message in first)
    marker = '/swarm — for the following user request only'
    assert wire.count(marker) == 1 and wire.index(marker) < wire.index(invocation), first
    assert 'await swarm.post' in wire and 'Named assignments take no `count`' in wire, first
    assert 'Host concurrency: 50' in wire and '"ollama:fixture"' in wire, first
    run.send('Next turn.\r')
    run.expect('Second reply.')
    assert len(run.requests) == 2, run.requests
    second = run.requests[1]['messages']
    assert not any(marker in str(message) for message in second), second
    assert run.quit() == 0, run.text
