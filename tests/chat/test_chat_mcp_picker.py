#!/usr/bin/env python3
"""MCP picker and slash lifecycle use a fake model and local stdio peers only."""
import json
from pathlib import Path
import shlex
import sys
import tempfile

from chat_driver import Chat


PEER = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
PYTHON = str(Path(sys.executable).absolute())
CONFIG = '.config/term-llm/mcp.json'


def definition(log):
    return {'command': PYTHON, 'args': [str(PEER), str(log)]}


def methods(path):
    return [json.loads(line)['method'] for line in path.read_text().splitlines()] if path.exists() else []


def tools(request):
    return {t['function']['name'] for t in request.get('tools', [])}


def lifecycle(root):
    demo, other, denied = [root / name for name in ('demo.log', 'other.log', 'denied.log')]
    # The bad peer must fail without evicting already-enabled peers.
    servers = dict(demo=definition(demo), redundant=definition(other), blocked=definition(denied),
                   broken={'command': '/usr/bin/false'}, remote={'url': 'http://127.0.0.1:9/mcp'})
    selection = json.dumps({'mcpServers': servers})
    policy = 'mcp: {servers: {blocked: {agents: [trusted]}}}\n'
    with Chat(('--strict-mcp-config', '--mcp-config', selection, '--tools', 'none'),
              turns=[['FIRST ANSWER'], ['SECOND ANSWER']], cols=118, config_suffix=policy) as chat:
        chat.send('/mcp list\r')
        chat.expect('Available MCP Servers')
        chat.expect('filesystem')
        chat.send('\x1b')
        chat.read(.12)
        chat.send('/mcp add filesystem\r')
        chat.expect('strict mode ignores global mcp.json')
        assert not (chat.root / CONFIG).exists()

        chat.send('kept draft')
        chat.read(.06)
        chat.send('\x14')
        chat.expect('MCP Servers')
        chat.send('demo')
        chat.expect('MCP Servers › demo')
        chat.send('\r')
        chat.expect('Started demo')
        assert methods(demo).count('initialize') == 1
        chat.send('\x1b')
        chat.read(.12)
        chat.send('\r')
        chat.expect('FIRST ANSWER')
        assert chat.requests[0]['messages'][-1]['content'] == 'kept draft'
        assert 'demo__add' in tools(chat.requests[0])
        chat.expect_idle()

        chat.send('/mcp start redun\r')
        chat.expect('Started redundant')
        chat.send('/mcp restart DEM\r')
        chat.expect('Restarted MCP server: demo')
        assert methods(demo).count('initialize') == 2
        chat.send('/mcp start blocked\r')
        chat.expect('denied by access policy')
        assert not denied.exists()
        chat.send('/mcp start broken\r')
        chat.expect('Failed to start broken')
        chat.send('/mcp status tools\r')
        chat.expect('MCP Status')
        chat.expect('demo__echo')
        chat.expect('redundant__echo')
        chat.send('\x1b')
        chat.read(.12)
        chat.send('/mcp login remote\r')
        chat.expect('no browser OAuth or token store')
        chat.send('/mcp logout remote\r')
        chat.expect('no browser OAuth or token store')
        chat.send('/mcp stop demo\r')
        chat.expect('Stopped demo')
        chat.send('remaining tools\r')
        chat.expect('SECOND ANSWER')
        active_tools = {name for name in tools(chat.requests[1]) if '__' in name}
        assert active_tools == {'redundant__add', 'redundant__echo', 'redundant__fail'}, chat.requests[1]
        assert methods(other).count('initialize') == 1
        assert not (chat.root / CONFIG).exists()
        assert chat.quit() == 0


def add_confirmation(root):
    log = root / 'added.log'
    # Shadow npx with a local, fixed fixture rather than installing anything.
    npx = root / 'npx'
    npx.write_text(f'#!/bin/sh\nexec {shlex.join([PYTHON, str(PEER), str(log)])}\n')
    npx.chmod(0o700)
    with Chat(('--tools', 'none'), turns=[], cols=120, env={'PATH': f'{root}:/usr/bin:/bin'}) as chat:
        chat.send('/mcp\r')
        chat.expect('MCP Quick Start')
        chat.send('\x1b')
        chat.read(.12)
        chat.send('/mcp add filesystem\r')
        chat.expect('@modelcontextprotocol/server-filesystem')
        chat.expect('y/n')
        assert not log.exists() and not (chat.root / CONFIG).exists()
        chat.send('n')
        chat.expect('nothing changed')
        assert not log.exists() and not (chat.root / CONFIG).exists()
        chat.send('\x1b[200~/mcp add filesystem\x1b[201~\r')
        chat.expect('Type the MCP command directly')
        assert not log.exists() and not (chat.root / CONFIG).exists()
        chat.send('/mcp add filesystem\r')
        chat.expect('y/n')
        chat.send('y')
        chat.expect('Enabled filesystem')
        row = json.loads((chat.root / CONFIG).read_text())['servers']['filesystem']
        assert row['command'] == 'npx' and row['args'] == ['-y', '@modelcontextprotocol/server-filesystem']
        assert methods(log).count('initialize') == 1
        assert not chat.requests
        assert chat.quit() == 0


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='chat-mcp-picker-') as tmp:
        root = Path(tmp).resolve()
        lifecycle(root)
        add_confirmation(root)
    print('OK: MCP slash lifecycle, picker draft, strict overlay, and denied starts/adds')
