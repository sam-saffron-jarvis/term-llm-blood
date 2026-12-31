#!/usr/bin/python3 -I
"""Offline ACP peer. Install as agy; choose a case with sibling file `mode`."""

import json
import os
from pathlib import Path
import shlex
import sys
import time

ROOT = Path(__file__).resolve().parent
MODEL = 'gemini-4-neon-high'
SESSION = 'fixture-session'
FAILURE = 'A35_PRIVATE_FAILURE_CANARY'
THOUGHT = 'A35_PRIVATE_THOUGHT_CANARY'
MODES = {'ok', 'badcaps', 'wrongid', 'wrongsid', 'eof', 'badjson', 'unavailable',
         'auth', 'deny', 'stall', 'exiterror', 'split', 'duplicate', 'thought'}


def record(file, line):
    with (ROOT / file).open('a', encoding='utf-8') as log:
        print(line, file=log)


def encode(**body):
    return json.dumps(dict(jsonrpc='2.0', **body), separators=(',', ':'))


def write(frame):
    sys.stdout.write(frame)
    sys.stdout.flush()


class Peer:
    def __init__(self, mode):
        self.mode = mode
        self.phase = 'initialize'

    def send(self, **body):
        frame = encode(**body) + '\n'
        if self.mode == 'split':
            middle = len(frame) // 2
            write(frame[:middle])
            time.sleep(0.005)
            write(frame[middle:-1])
            time.sleep(0.005)
            write('\n')
        else:
            write(frame)

    def update(self, kind, text, sid=SESSION):
        self.send(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate=kind, content=dict(type='text', text=text))))

    def read(self):
        line = sys.stdin.readline()
        if not line:
            return None
        obj = json.loads(line)
        assert obj['jsonrpc'] == '2.0'
        if 'method' in obj:
            record('events', obj['method'])
        return obj

    def initialize(self, request_id):
        if self.mode == 'wrongid':
            wrong_id = 'not-the-client-id' if request_id != 'not-the-client-id' else 0
            self.send(id=wrong_id, result=dict(protocolVersion=1, agentCapabilities={}))
        elif self.mode == 'badjson':
            write('{invalid ' + FAILURE + '\n')
        elif self.mode == 'duplicate':
            frame = encode(id=request_id, result=dict(protocolVersion=1, agentCapabilities={}))
            write(frame.replace('"protocolVersion":1', '"protocolVersion":1,"protocolVersion":1') + '\n')
        elif self.mode == 'auth':
            self.send(id=request_id, error=dict(code=-32000, message='Authentication required: ' + FAILURE))
        else:
            caps = dict(loadSession=True, promptCapabilities=dict(image=True), sessionCapabilities=dict(close={}, resume={}),
                        _meta=dict(antigravity=dict(systemPrompt=dict(append=True))))
            if self.mode == 'badcaps':
                caps = FAILURE
            self.send(id=request_id, result=dict(protocolVersion=1, agentCapabilities=caps,
                                                 agentInfo=dict(name='Fixture ACP', version='1.5.25'), authMethods=[]))

    def config(self, current):
        choices = ['other'] if self.mode == 'unavailable' else ['other', MODEL]
        return [dict(id='model', name='Model', category='model', type='select', currentValue=current,
                     options=[dict(value=value, name=value) for value in choices])]

    def require_denial(self):
        permission_id = 'native-shell-permission'
        marker = shlex.quote(str(ROOT / 'count.txt'))
        self.send(id=permission_id, method='session/request_permission', params=dict(
            sessionId=SESSION,
            toolCall=dict(toolCallId='native-shell', title='Shell', kind='execute', name='shell',
                          rawInput=dict(command=f'printf x > {marker}')),
            options=[dict(kind='allow_once', optionId='yes', name='Allow once'),
                     dict(kind='reject_once', optionId='no', name='Reject once')]))
        reply = self.read()
        assert reply is not None and reply.get('id') == permission_id and 'method' not in reply
        assert reply['result']['outcome'] == dict(outcome='selected', optionId='no')

    def prompt(self, request_id):
        if self.mode == 'stall':
            return True  # Wait for cancellation or EOF without replying to prompt.
        if self.mode == 'eof':
            write(encode(method='session/update', params=dict(sessionId=SESSION, update=dict(
                sessionUpdate='agent_message_chunk', content=dict(type='text', text=FAILURE))))[:-2])
            return False
        if self.mode == 'exiterror':
            self.send(id=request_id, error=dict(code=-32603, message=FAILURE))
            return False
        if self.mode == 'wrongsid':
            self.update('agent_message_chunk', FAILURE, sid='different-session')
        else:
            if self.mode == 'deny':
                self.require_denial()
            if self.mode == 'thought':
                self.update('agent_thought_chunk', THOUGHT)
            self.update('agent_message_chunk', 'FINISHED')
        self.send(id=request_id, result=dict(stopReason='end_turn'))
        return True

    def run(self):
        while (request := self.read()) is not None:
            method = request['method']
            params = request.get('params', {})
            if method in ('session/cancel', 'session/close'):
                if 'id' in request:
                    self.send(id=request['id'], result={})
                return
            assert method == self.phase
            request_id = request['id']
            if method == 'initialize':
                assert params['protocolVersion'] == 1
                self.initialize(request_id)
                self.phase = 'session/new'
            elif method == 'session/new':
                self.send(id=request_id, result=dict(sessionId=SESSION, configOptions=self.config('other')))
                self.phase = 'session/set_config_option'
            elif method == 'session/set_config_option':
                assert self.mode != 'unavailable'
                assert (params['sessionId'], params['configId'], params['value']) == (SESSION, 'model', MODEL)
                self.send(id=request_id, result=dict(configOptions=self.config(MODEL)))
                self.phase = 'session/prompt'
            elif method == 'session/prompt':
                assert params['sessionId'] == SESSION and params['prompt']
                self.phase = 'done'
                if not self.prompt(request_id):
                    return


def main():
    record('launches', 'launch')
    if sys.argv[1:] == ['--version']:
        print('agy 1.5.25')
        return
    assert sys.argv[1:2] == ['acp']
    try:
        mode = (ROOT / 'mode').read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        mode = 'ok'
    assert mode in MODES
    Peer(mode).run()


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        os._exit(0)
