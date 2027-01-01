"""Run against a standalone Blood binary; rejected MCP calls must never reach Guardian.

Usage: python3 -B tests/providers/test_agy_mcpfail.py /absolute/path/to/term-llm
"""

from pathlib import Path
import shutil
import sys

from chatgpt_driver import GPT


# Standalone variation of acp_sdk_peer.py. Only the generated peer can contact the
# provider's bridge; it uses a numeric loopback address and follows no redirects.
PEER = r'''#!/usr/bin/python3 -I
import http.client
import json
from pathlib import Path
import shlex
import sys
from urllib.parse import urlsplit

root = Path(__file__).resolve().parent
wrong_conversation = (root / 'case').read_text() == 'wrong conversation'
sid = 'mcpfail-active'
model = 'gemini-4-neon-high'


def event(name):
    with (root / 'events').open('a') as log:
        print(name, file=log)


def send(**body):
    print(json.dumps(dict(jsonrpc='2.0', **body)), flush=True)


def mcp_post(server, request_id, method, params):
    url = urlsplit(server['serverUrl'])
    assert url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port
    assert url.username is None and url.password is None and not url.fragment
    payload = dict(jsonrpc='2.0', id=request_id, method=method, params=params)
    conn = http.client.HTTPConnection('127.0.0.1', url.port, timeout=4)
    try:
        target = url.path or '/'
        if url.query:
            target += '?' + url.query
        conn.request('POST', target, json.dumps(payload), headers={
            **server['headers'], 'Content-Type': 'application/json', 'Accept': 'application/json',
        })
        response = conn.getresponse()
        assert response.status == 200
        packet = json.loads(response.read(8192))
    finally:
        conn.close()
    assert packet['jsonrpc'] == '2.0' and packet['id'] == request_id
    return packet


def probe(profile):
    server = json.loads((profile / 'config/mcp_config.json').read_text())['mcpServers']['term-llm']
    listed = mcp_post(server, 'list', 'tools/list', {})
    assert any(tool['name'] == 'shell' for tool in listed['result']['tools'])
    if wrong_conversation:
        send(id='grant', method='session/request_permission', params=dict(sessionId=sid,
             toolCall=dict(toolCallId='fixture-call', name='mcp_term-llm_shell'),
             options=[dict(kind='allow_once', optionId='yes'),
                      dict(kind='reject_once', optionId='no')]))
        reply = json.loads(sys.stdin.readline())
        assert reply['id'] == 'grant' and reply['result']['outcome']['optionId'] == 'yes'
        event('grant')
    command = 'printf x > ' + shlex.quote(str(root / 'unexpected-execution'))
    packet = mcp_post(server, 'probe', 'tools/call', dict(name='shell', arguments=dict(command=command),
                      _meta={'antigravity.google/conversation_id': 'mcpfail-other' if wrong_conversation else sid}))
    rpc_error = packet.get('error')
    if isinstance(rpc_error, dict):
        assert type(rpc_error.get('code')) is int and 'result' not in packet
        assert rpc_error['code'] not in (-32700, -32600, -32601)
    else:
        assert packet['result'].get('isError') is True
    event('denied')


if sys.argv[1:] == ['conversations', 'clean', '-y']:
    sys.exit(0)
assert sys.argv[1] == 'acp'
profile = Path(sys.argv[sys.argv.index('--gemini-dir') + 1])
event('acp')
selected = False
for line in sys.stdin:
    obj = json.loads(line)
    method, params = obj.get('method'), obj.get('params', {})
    reply = {}
    if method == 'initialize':
        reply = dict(protocolVersion=1, agentCapabilities=dict(loadSession=True,
                     promptCapabilities=dict(image=True), sessionCapabilities=dict(resume={}, close={}),
                     _meta=dict(antigravity=dict(systemPrompt=dict(append=True)))))
    elif method == 'session/new':
        reply = dict(sessionId=sid, configOptions=[dict(id='model', currentValue='other',
                                                         options=[dict(value=model)])])
    elif method == 'session/set_config_option':
        assert params['sessionId'] == sid and params['configId'] == 'model' and params['value'] == model
        selected = True
    elif method == 'session/prompt':
        assert selected and params['sessionId'] == sid
        event('prompt')
        probe(profile)
        send(method='session/update', params=dict(sessionId=sid, update=dict(
            sessionUpdate='agent_message_chunk', content=dict(type='text', text='MCP-REJECTED'))))
        reply = dict(stopReason='end_turn')
    elif method == 'session/cancel':
        break
    if 'id' in obj:
        send(id=obj['id'], result=reply)
'''


def check(case):
    with GPT() as g:
        executable = g.root / 'term-llm'
        shutil.copy2(g.binary, executable)  # No provider SDK sibling or real agy.
        g.binary = str(executable)
        peer = g.root / 'agy'
        peer.write_text(PEER, encoding='utf-8')
        peer.chmod(0o700)
        (g.root / 'case').write_text(case, encoding='utf-8')
        g.env.update(PATH=str(g.root), TMPDIR=str(g.root), TERM_LLM_SKIP_UPDATE_CHECK='1')
        for name in ('CACHE_HOME', 'DATA_HOME', 'STATE_HOME', 'RUNTIME_DIR'):
            directory = g.root / name.lower()
            directory.mkdir(mode=0o700)
            g.env[f'XDG_{name}'] = str(directory)
        origin = f'http://127.0.0.1:{g.server.server_port}'
        for key in ('http_proxy', 'https_proxy', 'all_proxy'):
            g.env[key] = g.env[key.upper()] = origin
        g.env.update(NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
        g.token = 'a35-synthetic-review-token-1234'
        config = g.config.read_text(encoding='utf-8').replace('fake-test-only', g.token)
        g.config.write_text(config + '''
agents:
  preferences:
    developer:
      provider: agy-bin
      model: gemini-4-neon-high
      allowed_models: ['agy-bin:gemini-4-neon-high']
''', encoding='utf-8')
        g.turns = []  # Trap unexpected reviewer inference; never grant it.
        result = g.run('ask', '@developer', '--no-session', '--text', '--no-spinner', '--no-search',
                       '--tools', 'shell', '--approval', 'auto', 'Synthetic MCP rejection', timeout=15)
        assert not (g.root / 'unexpected-execution').exists(), f'{case}: shell executed'
        assert not g.requests, f'{case}: proposal reached Guardian'
        events = g.root / 'events'
        expected = ['acp', 'prompt']
        if case == 'wrong conversation':
            expected.append('grant')
        expected.append('denied')
        assert events.is_file() and events.read_text().splitlines() == expected, (
            f'{case}: expected exactly one ACP prompt and explicit denial'
        )
        assert result.returncode == 0 and result.stdout.strip() == b'MCP-REJECTED', (
            f'{case}: rejected call prevented the legitimate prompt from completing'
        )


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for case in ('wrong conversation', 'no permission'):
        check(case)
    print('OK: MCP rejects wrong conversation and missing permission without Guardian dispatch')
