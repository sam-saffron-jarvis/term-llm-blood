#!/usr/bin/env python3
"""MCP code-mode tests using only a fake provider and a local stdio peer."""

import json
from pathlib import Path
import tempfile

from ask_driver import Ask, tool
from chat_driver import Chat


FIXTURE = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
FINAL = 'Final answer from fixture'
CODE = '''
text(Object.keys(tools).filter(name => name.startsWith("demo__")));
text(await describeTools(["demo__echo"]));
try {
    const result = await tools.demo__echo({value: "mcp-exact-value"});
    text(result);
    text(await tools.demo__fail({}));
} catch (error) {
    text(String(error));
}
'''


def calls(log):
    if not log.exists():
        return []
    return [entry['params'] for line in log.read_text().splitlines()
            if (entry := json.loads(line)).get('method') == 'tools/call']


def check(mode, decision):
    with tempfile.TemporaryDirectory(prefix='code-mcp-fixture-') as tmp:
        log = Path(tmp) / 'calls.jsonl'
        cfg = json.dumps({'mcpServers': {
            'demo': {'command': 'python3', 'args': [str(FIXTURE), str(log)]},
            'unselected': {'command': '/nonexistent/term-llm-mcp'},
        }})
        args = ('--tools', 'spawn_script', '--mcp', 'demo', '--mcp-config', cfg)
        script = {'code': CODE, 'label': 'MCP test'}
        if mode == 'ask':
            session = Ask(args=args, turns=[[tool('cell', 'spawn_script', json.dumps(script))], [FINAL]],
                          tty=decision != 'noninteractive')
        else:
            session = Chat(args=args, turns=[{'calls': [('cell', 'spawn_script', script)]}, [FINAL]])
        with session as s:
            if mode == 'chat':
                s.send('Run MCP test\r')
            if decision != 'noninteractive':
                s.expect('Allow demo__echo?', timeout=8)
                assert not calls(log), calls(log)
            if decision == 'revoke':
                config = s.root / '.config/term-llm/config.yaml'
                with config.open('a') as file:
                    file.write('\nmcp:\n  servers:\n    demo:\n      agents: []\n')
            if decision != 'noninteractive':
                s.send('n' if decision == 'deny' else 'y')
            if decision == 'allow':
                s.expect('Allow demo__fail?', timeout=8)
                assert calls(log) == [{'name': 'echo', 'arguments': {'value': 'mcp-exact-value'}}]
                s.send('y')
            s.expect(FINAL, timeout=8)
            assert len(s.requests) == 2, s.requests
            observed = s.requests[-1]['messages'][-1]['content']
            lines = observed.splitlines()
            assert json.loads(lines[0]) == ['demo__add', 'demo__echo', 'demo__fail'], observed
            [descriptor] = json.loads(lines[1])
            assert set(descriptor) == {'description', 'inputSchema', 'name', 'outputSchema', 'returns', 'schema_hash'}, descriptor
            assert descriptor['name'] == 'demo__echo' and descriptor['description'] == 'Echo a value.', descriptor
            assert descriptor['outputSchema'] == {'type': 'object', 'properties': {'value': {}}, 'required': ['value']}, descriptor
            assert len(bytes.fromhex(descriptor['schema_hash'])) == 32, descriptor
            assert descriptor['returns'].startswith('MCP: {content, structuredContent?, isError?}; native:'), descriptor
            assert 'unselected__' not in observed, observed
            if decision == 'allow':
                assert 'structuredContent' in observed and 'mcp-exact-value' in observed, observed
                assert 'annotations' in observed and 'fixture://echo' in observed, observed
                assert '"isError":true' in observed and 'fixture failure' in observed, observed
                assert calls(log) == [{'name': 'echo', 'arguments': {'value': 'mcp-exact-value'}},
                                      {'name': 'fail', 'arguments': {}}], calls(log)
            else:
                assert 'denied' in observed, observed
                assert not calls(log), calls(log)
            assert (s.finish() if mode == 'ask' else s.quit()) == 0, s.text[-900:]


if __name__ == '__main__':
    for mode in ('ask', 'chat'):
        for decision in ('allow', 'deny', 'revoke'):
            check(mode, decision)
    check('ask', 'noninteractive')
    print('OK: scripts preserve MCP content and structured results; denied and revoked calls do not dispatch')
