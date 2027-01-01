"""Synthetic MCP stdio peer: python3 mcp_fixture.py LOG_PATH."""

import json
import sys


NEXT_PAGE = 'page-2'


def tool(name, description, properties, required):
    return {
        'name': name,
        'description': description,
        'inputSchema': {'type': 'object', 'properties': properties, 'required': required},
    }


ADD = tool('add', 'Add two numbers.', {'a': {'type': 'number'}, 'b': {'type': 'number'}}, ['a', 'b'])
ECHO = tool('echo', 'Echo a value.', {'value': {}}, ['value'])
ECHO['outputSchema'] = {'type': 'object', 'properties': {'value': {}}, 'required': ['value']}
FAIL = tool('fail', 'Return a tool error.', {}, [])


def error(code, message):
    return {'error': {'code': code, 'message': message}}


def content(text, failed=False):
    return {'result': {'content': [{'type': 'text', 'text': text}], 'isError': failed}}


def dispatch(method, params):
    if method == 'initialize':
        version = params.get('protocolVersion')
        if not isinstance(version, str) or not version:
            return error(-32602, 'Invalid protocol version')
        return {'result': {
            'protocolVersion': version,
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'mcp-fixture', 'version': '1.0'},
        }}
    if method == 'ping':
        return {'result': {}}
    if method == 'tools/list':
        cursor = params.get('cursor')
        if cursor is None or cursor == '':
            return {'result': {'tools': [ADD], 'nextCursor': NEXT_PAGE}}
        if cursor == NEXT_PAGE:
            return {'result': {'tools': [ECHO, FAIL]}}
        return error(-32602, 'Unknown cursor')
    if method == 'tools/call':
        name = params.get('name')
        args = params.get('arguments', {})
        if not isinstance(args, dict):
            return error(-32602, 'Invalid tool arguments')
        if name == 'add':
            a, b = args.get('a'), args.get('b')
            if type(a) not in (int, float) or type(b) not in (int, float):
                return content('add requires numeric a and b', failed=True)
            try:
                return content(str(a + b))
            except (OverflowError, ValueError):
                return content('add result is out of range', failed=True)
        if name == 'echo':
            if 'value' not in args:
                return content('echo requires value', failed=True)
            value = args['value']
            result = content(value if isinstance(value, str) else json.dumps(value))
            result['result']['content'][0]['annotations'] = {'audience': ['assistant']}
            result['result']['content'].append({
                'type': 'resource',
                'resource': {'uri': 'fixture://echo', 'mimeType': 'text/plain', 'text': ''},
            })
            result['result']['structuredContent'] = {'value': value}
            return result
        if name == 'fail':
            return content('fixture failure', failed=True)
        return error(-32602, 'Unknown tool')
    return error(-32601, 'Method not found')


def send(request_id, response):
    print(json.dumps({'jsonrpc': '2.0', 'id': request_id, **response}), flush=True)


def serve(log_path):
    with open(log_path, 'a', encoding='utf-8', buffering=1) as log:
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
            except (ValueError, RecursionError):
                send(None, error(-32700, 'Parse error'))
                continue
            log.write(json.dumps(request) + '\n')
            if (not isinstance(request, dict) or request.get('jsonrpc') != '2.0'
                    or not isinstance(request.get('method'), str)):
                send(None, error(-32600, 'Invalid request'))
                continue
            if 'id' not in request:
                continue  # Notifications, including notifications/initialized, have no reply.
            request_id = request['id']
            if request_id is not None and type(request_id) not in (str, int, float):
                send(None, error(-32600, 'Invalid request id'))
                continue
            params = request.get('params', {})
            response = (dispatch(request['method'], params) if isinstance(params, dict)
                        else error(-32602, 'Invalid params'))
            send(request_id, response)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: python3 mcp_fixture.py LOG_PATH')
    serve(sys.argv[1])
