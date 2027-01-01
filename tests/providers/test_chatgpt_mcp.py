#!/usr/bin/env python3
"""Check ChatGPT Responses ↔ MCP approval, execution and result identity in ask and chat."""
import json
import os
import pty
import subprocess

from chat_driver import Chat
from chatgpt_driver import GPT
from test_chatgpt_code import expect, expect_idle
from test_mcp_chat import FIXTURE, read_log
from test_tty import Terminal


ARGS = {'a': 35, 'b': 7}
CALL = dict(type='function_call', id='fc_sum', call_id='call_sum', name='demo__add',
            arguments=json.dumps(ARGS), status='completed')
FINAL = 'Result received'


def check(command):
    with GPT() as g:
        log = g.root / 'mcp.log'
        config = {'servers': {'demo': {'command': 'python3', 'args': [str(FIXTURE), str(log)]}}}
        g.turns = [[dict(type='response.output_item.done', output_index=0, item=CALL),
                    dict(type='response.completed', response=dict(status='completed', output=[CALL]))], FINAL]
        argv = [g.binary, command, '--mcp', 'demo', '--strict-mcp-config', '--mcp-config', json.dumps(config)]
        if command == 'ask':
            argv += ['--text', 'Add these numbers']

        def calls():
            return [r['params'] for r in read_log(log) if r.get('method') == 'tools/call']

        master, slave = pty.openpty()
        try:
            Chat._set_size(slave, 80, 24)
            with subprocess.Popen(argv, cwd=g.root, env=g.env, stdin=slave, stdout=slave,
                                  stderr=slave, start_new_session=True) as child:
                try:
                    os.close(slave)
                    slave = None
                    terminal = Terminal(master)
                    if command == 'chat':
                        expect(terminal, 'gpt-6.2-sol-medium')
                        terminal.send(b'Add these numbers\r')
                    expect(terminal, 'Allow demo__add?')
                    expect(terminal, 'y/n')
                    assert not calls() and len(g.requests) == 1
                    terminal.send(b'y')
                    expect(terminal, FINAL)
                    if command == 'chat':
                        expect_idle(terminal, FINAL)
                        terminal.send(b'/quit\r')
                    assert child.wait(timeout=3) == 0
                finally:
                    if child.poll() is None:
                        child.kill()
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)
        [params] = calls()
        assert params['name'] == 'add' and params['arguments'] == ARGS, params
        first, second = g.requests
        assert any(t.get('name') == CALL['name'] for t in first['tools'])
        call, output = second['input'][-2:]
        assert call['type'] == 'function_call' and call['name'] == CALL['name']
        assert json.loads(call['arguments']) == ARGS
        assert output['type'] == 'function_call_output' and output['output'] == '42', output
        assert call['call_id'] == output['call_id'] == CALL['call_id']


if __name__ == '__main__':
    for mode in ('chat', 'ask'):
        check(mode)
        print('OK:', mode, 'approved one MCP call and replayed its result under the original ChatGPT call ID')
