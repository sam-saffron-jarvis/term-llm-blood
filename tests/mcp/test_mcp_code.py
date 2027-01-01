#!/usr/bin/env python3
"""Run with python3 -B tests/mcp/test_mcp_code.py ./term-llm."""

import json
from pathlib import Path
import tempfile
import time

from chat_driver import Chat


FIXTURE = str((Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py').resolve())
CODE_TOOL = 'spawn_script'
MCP_TOOLS = ('demo__add', 'demo__echo', 'demo__fail')
FINAL = 'Final OK'


def function_tools(request):
    return {
        entry['function']['name']: entry['function']
        for entry in request.get('tools', [])
        if entry.get('type') == 'function'
    }


def logged_methods(path):
    if not path.exists():
        return []
    methods = []
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            return []
        if isinstance(record, dict) and isinstance(record.get('method'), str):
            methods.append(record['method'])
    return methods


with tempfile.TemporaryDirectory(prefix='mcp-chat-code-') as tmp:
    log = Path(tmp) / 'demo.jsonl'
    config = {
        'mcpServers': {
            'demo': {
                'command': 'python3',
                'args': [FIXTURE, str(log)],
            },
            # Not selected by --mcp demo, so it must never be launched.
            'dormant': {
                'command': '/nonexistent/term-llm-mcp-dormant',
                'args': [],
            },
        }
    }
    with Chat(
        args=(
            '--tools', 'spawn_script',
            '--mcp', 'demo',
            '--mcp-config', json.dumps(config),
        ),
        turns=[[FINAL]],
        gap=0,
    ) as s:
        # Catalog only: the model answers without invoking any tool.
        s.send('hello\r')
        s.expect(FINAL)

        assert len(s.requests) == 1, s.requests
        request = s.requests[0]
        tools = function_tools(request)
        names = [
            entry['function']['name']
            for entry in request.get('tools', [])
            if entry.get('type') == 'function'
        ]
        assert len(names) == len(set(names)), names

        # Both the code tool and every demo MCP tool share one catalog.
        assert CODE_TOOL in tools, names
        for name in MCP_TOOLS:
            assert name in tools, names
            assert tools[name]['parameters']['type'] == 'object', tools[name]
        assert not any(name.startswith('dormant__') for name in names), names

        # The fixture served tools/list; nothing invoked a tool.
        methods = []
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            methods = logged_methods(log)
            if 'tools/list' in methods:
                break
            time.sleep(0.02)
        assert 'tools/list' in methods, (log.exists(), methods)
        assert 'tools/call' not in methods, methods

        assert s.quit() == 0, s.text

print('OK: chat --tools spawn_script coexists with --mcp catalog without invocation')
