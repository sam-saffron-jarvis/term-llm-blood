#!/usr/bin/env python3
"""Skill discovery and invocation in the real chat PTY, with no external model."""
import json

from chat_driver import Chat


def skill(name, body, metadata=''):
    return f'---\nname: {name}\ndescription: Metadata for {name}\n{metadata}---\n{body}\n'


def main():
    files = {
        '.skills/fixture/SKILL.md': skill('fixture', 'ONE-TURN $ARGUMENTS[0] | $ARGUMENTS', 'argument-hint: "[task]"\n'),
        '.skills/fixture/references/example.md': 'NEVER-OPEN-REFERENCE',
        '.skills/help/SKILL.md': skill('help', 'COLLIDING-SKILL'),
        '.skills/private/SKILL.md': skill('private', 'NEVER-LOAD-PRIVATE', 'user-invocable: false\n'),
        '.skills/forked/SKILL.md': skill('forked', 'NEVER-RUN-WITHOUT-ISOLATION', 'context: fork\nagent: reviewer\n'),
    }
    with Chat(('--tools', 'none'), cols=112, files=files,
              turns=[['DIRECT FINISHED'], ['SHORTHAND FINISHED'], ['COLLISION FINISHED'], ['ORDINARY FINISHED']]) as chat:
        chat.send('/sk list\r')
        chat.expect('Metadata for fixture')
        chat.expect('/help is a built-in command')
        assert 'Metadata for private' not in chat.text
        chat.send('q')
        chat.read(.1)
        chat.send('/skill show fixture\r')
        chat.expect('Description: Metadata for fixture')
        chat.expect('example.md')
        chat.send('q')
        chat.read(.1)
        chat.send('/skills active\r')
        chat.expect('No active isolated skill runs.')
        chat.send('/skills cancel run-missing\r')
        chat.expect('Active isolated skill run "run-missing" not found')
        chat.send('/skills run private\r')
        chat.expect('user-invocable is false')
        chat.send('/skills run forked\r')
        chat.expect('only main is available')
        assert not chat.requests

        chat.send('/fixt')
        chat.expect('/fixture [task]')
        chat.send('\t"two words"\r')
        chat.expect('DIRECT FINISHED')
        chat.expect_idle()
        chat.send('/skills fixture three\r')
        chat.expect('SHORTHAND FINISHED')
        chat.expect_idle()
        chat.send('/help\r')
        chat.expect('Help')  # Built-in beats an exactly colliding user skill.
        chat.send('q')
        chat.read(.1)
        chat.send('/skills run help\r')
        chat.expect('COLLISION FINISHED')
        chat.expect_idle()
        chat.send('Ordinary prompt\r')
        chat.expect('ORDINARY FINISHED')
        assert chat.quit() == 0

        sent = chat.requests
        assert len(sent) == 4
        assert sent[0]['messages'][-1]['content'] == '/fixture "two words"'
        assert 'ONE-TURN two words | "two words"' in sent[0]['messages'][0]['content']
        assert sent[1]['messages'][-1]['content'] == '/fixture three'
        assert 'ONE-TURN three | three' in sent[1]['messages'][0]['content']
        assert sent[2]['messages'][-1]['content'] == '/skills run help'
        assert 'COLLIDING-SKILL' in sent[2]['messages'][0]['content']
        assert 'ONE-TURN' not in json.dumps(sent[3]) and 'COLLIDING-SKILL' not in json.dumps(sent[3])
        for token in ('NEVER-OPEN-REFERENCE', 'NEVER-LOAD-PRIVATE', 'NEVER-RUN-WITHOUT-ISOLATION'):
            assert token not in chat.text + json.dumps(sent)


if __name__ == '__main__':
    main()
    print('OK: skill slash completion, aliases, metadata, scoped activation, and collisions')
