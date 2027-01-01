#!/usr/bin/env python3
"""Exercise a local ChatGPT Responses tool turn: python3 -B tests/providers/test_chatgpt_code.py ./term-llm."""

import json
import os
import pty
import subprocess

from cell_fixture import cell_receipt
from chat_driver import Chat, _visible
from chatgpt_driver import GPT
from test_tty import Terminal


CALL_ID = 'call_spawn_arithmetic'
CODE = 'return 74 * 19 + 3'
PROMPT = 'Please calculate with JavaScript'
FINAL = 'Arithmetic confirmed'


def tool_turn():
    args = json.dumps({'code': CODE})
    item = dict(type='function_call', id='fc_arithmetic', call_id=CALL_ID,
                name='spawn_script', arguments=args, status='completed')
    split = len(args) // 2
    return [
        dict(type='response.output_item.added', output_index=0,
             item={**item, 'arguments': '', 'status': 'in_progress'}),
        *[dict(type='response.function_call_arguments.delta', output_index=0,
               item_id=item['id'], delta=part) for part in (args[:split], args[split:])],
        dict(type='response.output_item.done', output_index=0, item=item),
        dict(type='response.completed', response=dict(
            id='resp_arithmetic', status='completed', output=[item],
            usage=dict(input_tokens=7, output_tokens=4, total_tokens=11))),
    ]


def expect(terminal, marker):
    while marker not in _visible(bytes(terminal.output)):
        if not terminal.read():
            raise AssertionError((marker, _visible(bytes(terminal.output))[-900:]))


def expect_idle(terminal, answer):
    while True:
        tail = _visible(bytes(terminal.output)).split(answer, 1)[-1]
        if any(line.startswith('gpt-6.2-sol-medium') and 'Thinking' not in line
               and 'Responding' not in line for line in tail.split('\n')[:-1]):
            return
        if not terminal.read():
            raise AssertionError(('idle', tail[-900:]))


def chat(g):
    master, slave = pty.openpty()
    try:
        Chat._set_size(slave, 80, 24)
        env = {**g.env, 'TERM': 'xterm-256color'}
        with subprocess.Popen(
            [g.binary, 'chat', '--tools', 'spawn_script'], cwd=g.root, env=env,
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
        ) as child:
            try:
                os.close(slave)
                slave = None
                terminal = Terminal(master)
                expect(terminal, 'gpt-6.2-sol-medium')
                terminal.send((PROMPT + '\r').encode())
                expect(terminal, FINAL)
                expect_idle(terminal, FINAL)
                terminal.send(b'/quit\r')
                while terminal.read():
                    pass
                assert child.wait(timeout=2) == 0, _visible(bytes(terminal.output))[-900:]
            finally:
                if child.poll() is None:
                    child.kill()
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


def check():
    with GPT() as g:
        g.turns = [tool_turn(), FINAL]
        g.gap = 0
        chat(g)
        assert len(g.requests) == 2, g.requests
        first, second = g.requests
        for request in (first, second):
            tools = [t for t in request.get('tools', [])
                     if t.get('type') == 'function' and t.get('name') == 'spawn_script']
            assert len(tools) == 1, request
            params = tools[0]['parameters']
            assert params['type'] == 'object', params
            assert params['properties']['code']['type'] == 'string', params
            assert 'code' in params['required'], params

        assert [(item['role'], item['content']) for item in first['input']] == [
            ('developer', 'You are a helpful assistant.'), ('user', PROMPT),
        ], first
        items = second['input']
        assert items[:-2] == first['input'], items
        call, result = items[-2:]
        assert call['type'] == 'function_call' and call['name'] == 'spawn_script', call
        assert json.loads(call['arguments']) == {'code': CODE}, call
        assert result['type'] == 'function_call_output', result
        assert call['call_id'] == result['call_id'] == CALL_ID, items
        receipt = cell_receipt(result['output'])
        assert receipt['status'] == 'completed' and receipt['cell_id'], receipt
        assert receipt['output'] == '1409' and not receipt.get('error'), receipt

    print('OK: ChatGPT tool replay carries the computed spawn_script receipt and renders the second response')


if __name__ == '__main__':
    check()
