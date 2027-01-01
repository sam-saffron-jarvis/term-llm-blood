#!/usr/bin/python3 -I
"""Offline ACP test double; installed as agy in a temporary PATH by test_agy_sdk_direct."""
import json
import os
from pathlib import Path
import sys
import urllib.request

root = Path(__file__).resolve().parent

def log(s):
    with (root / 'events').open('a') as f:
        print(s, file=f)


def send(**body):
    print(json.dumps(dict(jsonrpc='2.0', **body)), flush=True)


assert 'SECRET_FOR_TEST' not in os.environ
assert 'TERM_LLM_AGY_PROXY_ROOT' not in os.environ
assert Path.cwd().name == 'neutral' and (Path.cwd() / '.git').is_dir()
if sys.argv[1] == 'conversations':
    assert sys.argv[2:4] == ['clean', '-y']
    log('clean')
    sys.exit(0)
assert sys.argv[1] == 'acp'
log('acp')
profile = Path(sys.argv[sys.argv.index('--gemini-dir') + 1])
sid = 'fixture-session'
model = 'gemini-4-neon-high'
selected = False
for line in sys.stdin:
    obj = json.loads(line)
    method = obj.get('method')
    params = obj.get('params', {})
    reply = {}
    if method == 'initialize':
        reply = dict(protocolVersion=1, agentCapabilities=dict(loadSession=True,
                     promptCapabilities=dict(image=True), sessionCapabilities=dict(resume={}, close={}),
                     _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
    elif method == 'session/new':
        reply = dict(sessionId=sid, configOptions=[dict(id='model', currentValue='other', options=[dict(value=model)])])
    elif method == 'session/set_config_option':
        assert params['configId'] == 'model' and params['value'] == model
        selected = True
        log(model)
    elif method == 'session/prompt':
        assert selected
        text = str(params['prompt'])
        log('prompt')
        if 'PROPOSE' in text and '[replayed tool]' not in text:
            for n, name in enumerate(['shell', 'mcp_term-llm_not_registered', 'mcp_term-llm_shell']):
                send(id=900+n, method='session/request_permission', params=dict(sessionId=sid,
                    toolCall=dict(toolCallId=f'call-{n}', name=name),
                    options=[dict(kind='allow_once', optionId='yes'), dict(kind='reject_once', optionId='no')]))
                response = json.loads(sys.stdin.readline())
                assert response['result']['outcome']['optionId'] == ('yes' if n == 2 else 'no')
            log('permission')
            server = json.loads((profile/'config/mcp_config.json').read_text())['mcpServers']['term-llm']
            assert server['serverUrl'].startswith('http://127.0.0.1:')
            payload = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(name='shell',
                        arguments=dict(command='printf x >> count.txt'), _meta={'antigravity.google/conversation_id':sid}))
            req = urllib.request.Request(server['serverUrl'], json.dumps(payload).encode(),
                    {'Content-Type':'application/json', 'Accept':'application/json, text/event-stream', **server['headers']})
            try:
                urllib.request.urlopen(req, timeout=10).read()
            except OSError:
                pass
            # Cancellation closes the provider after the proposal, before any local execution.
            continue
        if 'PROPOSE' in text:
            assert '[replayed assistant]' in text and 'count.txt' in text
            log('receipt')
        send(method='session/update', params=dict(sessionId=sid, update=dict(sessionUpdate='agent_message_chunk',
            content=dict(type='text', text='FINISHED'))))
        reply = dict(stopReason='end_turn')
    elif method == 'session/cancel':
        break
    if 'id' in obj:
        send(id=obj['id'], result=reply)
