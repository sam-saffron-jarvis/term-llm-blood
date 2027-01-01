"""A synthetic Claude Code. install() writes it as `claude` in a directory.

The script file next to it lists replies, one per user message it is sent. Each
reply is a list of model messages: {"text": ...} or {"calls": [[name, args]]}.
Calls go to the real bridge as parallel MCP requests, as Claude Code sends them.
Everything it is given is appended to `events`, one JSON document per line.
"""

import json
import sys
from pathlib import Path


def install(directory, replies):
    directory = Path(directory)
    source = Path(__file__).read_text(encoding='utf-8')
    peer = directory / 'claude'
    peer.write_text(f'#!{sys.executable} -I\n' + source, encoding='utf-8')
    peer.chmod(0o700)
    (directory / 'replies.json').write_text(json.dumps(replies), encoding='utf-8')
    return peer


def events(directory, kind=None):
    path = Path(directory) / 'events'
    lines = path.read_text(encoding='utf-8').splitlines() if path.exists() else []
    found = [json.loads(line) for line in lines]
    return [e for e in found if kind is None or e['kind'] == kind]


def main():
    import os
    import threading
    import urllib.error
    import urllib.request

    root = Path(__file__).resolve().parent
    lock = threading.Lock()

    def log(kind, **fields):
        with lock, open(root / 'events', 'a', encoding='utf-8') as out:
            out.write(json.dumps(dict(kind=kind, pid=os.getpid(), **fields)) + '\n')

    def emit(**frame):
        print(json.dumps(frame), flush=True)

    args = sys.argv[1:]
    secret = ''
    if 'CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR' in os.environ:
        with os.fdopen(int(os.environ['CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR'])) as pipe:
            secret = pipe.read()
    log('launch', args=args, env=dict(os.environ), cwd=os.getcwd(), secret=secret)
    message = json.loads(sys.stdin.readline())
    log('prompt', message=message)

    counter = root / 'turns'
    index = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(index + 1))
    script = json.loads((root / 'replies.json').read_text(encoding='utf-8'))[index]

    server = headers = None
    if '--mcp-config' in args:
        path = args[args.index('--mcp-config') + 1]
        log('config', mode=oct(os.stat(path).st_mode & 0o777))
        server = json.loads(Path(path).read_text(encoding='utf-8'))['mcpServers']['term-llm']
        headers = {**server['headers'], 'Content-Type': 'application/json'}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def rpc(method, params, number, auth=None):
        body = json.dumps(dict(jsonrpc='2.0', id=number, method=method, params=params)).encode()
        request = urllib.request.Request(server['url'], body, {**headers, **(auth or {})})
        with opener.open(request, timeout=60) as response:
            text = response.read().decode()
        if text.startswith('{'):
            return json.loads(text)
        return json.loads(next(line[6:] for line in text.splitlines() if line.startswith('data: ')))

    session = args[args.index('--resume') + 1] if '--resume' in args else f'session-{index}'
    emit(type='system', subtype='init', session_id=session)
    if server:
        assert rpc('server/discover', {}, 0)['error']['code'] == -32601
        rpc('initialize', {'protocolVersion': '2025-11-25'}, 1)
        log('tools', tools=rpc('tools/list', {}, 2)['result']['tools'])
        try:
            rpc('tools/list', {}, 3, {'Authorization': 'Bearer wrong'})
            log('unauthorized')
        except (OSError, urllib.error.URLError):
            pass

    final = ''
    serial = 0
    for number, step in enumerate(script):
        if 'fail' in step:
            emit(type='result', subtype='success', is_error=True, result=step['fail'])
            return 1
        if 'stderr' in step:
            print(step['stderr'], file=sys.stderr)
            return 1
        usage = dict(input_tokens=2, output_tokens=1, cache_read_input_tokens=5)
        emit(type='stream_event', event=dict(type='message_start', message=dict(id=f'm{number}', usage=usage)))
        calls = []
        for name, arguments in step.get('calls', []):
            serial += 1
            calls.append((f'toolu_{index}_{serial}', name, arguments))
            emit(type='stream_event', event=dict(type='content_block_start', content_block=dict(
                type='tool_use', id=calls[-1][0], name='mcp__term-llm__' + name)))
        final = step.get('text', '')
        for part in (final[:3], final[3:]):
            if part:
                emit(type='stream_event', event=dict(type='content_block_delta', delta=dict(
                    type='text_delta', text=part)))
        emit(type='stream_event', event=dict(type='message_delta', usage=dict(output_tokens=4)))
        emit(type='stream_event', event=dict(type='message_stop'))

        def call(identifier, name, arguments, number):
            log('call', id=identifier)
            answer = rpc('tools/call', {'name': name, 'arguments': arguments, '_meta': {
                'claudecode/toolUseId': identifier}}, number)
            log('result', id=identifier, result=answer['result'])

        threads = [threading.Thread(target=call, args=(*c, 100 + serial + i)) for i, c in enumerate(calls)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    emit(type='result', subtype='success', is_error=False, result=final, session_id=session,
         usage=dict(input_tokens=999, output_tokens=999))
    log('eof', rest=sys.stdin.read())
    return 0


if __name__ == '__main__':
    sys.exit(main())
