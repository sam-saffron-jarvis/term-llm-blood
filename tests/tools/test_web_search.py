#!/usr/bin/env python3
"""Pinned Go parity: Search flags, provider wire, and read_url private-host checks."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading

from ask_driver import Ask, tool
from chat_driver import Chat


@contextmanager
def server(respond):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def request(self):
            length = int(self.headers.get('Content-Length', 0))
            row = (self.path, dict(self.headers.items()), self.rfile.read(length))
            requests.append(row)
            status, headers, body = respond(*row)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = request

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as http:
        thread = threading.Thread(target=http.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{http.server_port}', requests
        finally:
            http.shutdown()
            thread.join()


def names(req):
    return [t['function']['name'] for t in req.get('tools', ()) if t.get('type') == 'function']


def result(run):
    return next(m['content'] for m in run.requests[1]['messages'] if m['role'] == 'tool')


def ask(name, arguments, config, args=('--search',), env=None, disabled=False):
    with Ask(args=args, turns=[[tool('web1', name, json.dumps(arguments))], ['OK']],
             start=.01, gap=.01, config_suffix=config, env=env) as run:
        status = run.finish(timeout=8)
        if disabled and len(run.requests) == 1:
            assert status == 0 or b'tools are disabled' in run.stderr, (run.stdout, run.stderr, run.requests)
            return names(run.requests[0]), ''
        assert status == 0, (run.stdout, run.stderr, run.requests)
        return names(run.requests[0]), result(run)


def search_provider_contract():
    # Go internal/search/base_url_test.go and authenticated redirect test.
    def parallel(path, headers, body):
        if json.loads(body)['search_queries'] == ['redirect']:
            return 302, {'Location': '/must-not-visit'}, b''
        return 200, {}, json.dumps({'results': [
            {'title': 'Result', 'url': 'https://example.org/doc', 'excerpts': ['One.', 'Two.']},
            {'title': '', 'url': 'https://example.org/skip'},
        ]}).encode()

    with server(parallel) as (endpoint, requests):
        config = ('search:\n  provider: parallel\n  parallel:\n'
                  '    api_key: fixture-search-key\n    base_url: ${FIXTURE_SEARCH_ROOT}\n')
        env = {'FIXTURE_SEARCH_ROOT': endpoint + '/nested/v1/'}
        defs, receipt = ask('web_search', {'query': ' café & x=?/# +雪 ', 'max_results': 200}, config, env=env)
        assert set(defs) == {'read_url', 'web_search'}, defs
        assert receipt == '- [Result](https://example.org/doc) - One.\n\nTwo.', receipt
        path, headers, data = requests[0]
        assert path == '/nested/v1/search' and {k.lower(): v for k, v in headers.items()}['x-api-key'] == 'fixture-search-key', requests
        assert json.loads(data) == {'search_queries': ['café & x=?/# +雪'], 'mode': 'basic',
                                    'advanced_settings': {'max_results': 20}}, requests
        _, receipt = ask('web_search', {'query': 'redirect'}, config, env=env)
        assert 'parallel http 302' in receipt and len(requests) == 2, (receipt, requests)
        defs, receipt = ask('web_search', {'query': 'denied'}, config, args=('--search', '--no-search'), env=env, disabled=True)
        assert defs == [] and len(requests) == 2, (defs, receipt, requests)


def missing_key_fallback():
    html = b'''<a href="https://duckduckgo.com/l/?uddg=https%253A%252F%252Fexample.org%252Fpage" class="result-link">Example &amp; doc</a>
<span class="result-snippet">Read the <b>docs</b>.</span>'''
    with server(lambda *_: (200, {'Content-Type': 'text/html'}, html)) as (endpoint, requests):
        config = f'search:\n  provider: brave\n  duckduckgo:\n    base_url: {endpoint}/nested\n'
        defs, receipt = ask('web_search', {'query': 'fixture & words'}, config)
        assert set(defs) == {'web_search', 'read_url'}
        assert receipt == '- [Example & doc](https://example.org/page) - Read the docs.', receipt
        assert [r[0] for r in requests] == ['/nested/lite/?q=fixture+%26+words'], requests


def exa_default_contract():
    # Go internal/search/exa_mcp_test.go defaults to Exa MCP and never supplies
    # EXA_API_KEY to a custom endpoint unless it was explicitly configured.
    def exa(path, headers, body):
        request = json.loads(body)
        method = request['method']
        assert all(k.lower() != 'x-api-key' for k in headers), headers
        if method == 'initialize':
            reply = {'protocolVersion': request['params']['protocolVersion'],
                     'capabilities': {'tools': {}}, 'serverInfo': {'name': 'fixture', 'version': '1'}}
        elif method == 'notifications/initialized':
            return 202, {}, b''
        else:
            assert method == 'tools/call' and request['params'] == {
                'name': 'web_search_exa', 'arguments': {'query': 'exa fixture', 'numResults': 20}}, request
            reply = {'content': [{'type': 'text', 'text': (
                'Title: Exa result\nURL: https://example.org/exa\nHighlights:\nFirst line.\n'
                'Author: skip\nSecond line.\n---\nTitle: Incomplete\n')} ]}
        response = {'jsonrpc': '2.0', 'id': request['id'], 'result': reply}
        return 200, {'Content-Type': 'application/json'}, json.dumps(response).encode()

    with server(exa) as (endpoint, requests):
        config = f'search:\n  exa_mcp:\n    url: {endpoint}/mcp\n  fetch_provider: none\n'
        defs, receipt = ask('web_search', {'query': 'exa fixture'}, config, env={'EXA_API_KEY': 'never-forward'})
        assert defs == ['web_search'] and len(requests) == 3, (defs, requests)
        assert receipt == '- [Exa result](https://example.org/exa) - First line. Second line.', receipt


def reader_contract():
    with server(lambda *_: (200, {}, b'private')) as (private, private_requests):
        with server(lambda *_: (200, {}, ('雪' * 50001).encode())) as (reader, reader_requests):
            config = f'tools:\n  max_tool_output_chars: 100000\nsearch:\n  jina:\n    base_url: {reader}/nested\n'
            for target in [private + '/secret', 'localhost', 'http://[::ffff:127.0.0.1]/',
                           'https://metadata.google.internal/secret']:
                defs, receipt = ask('read_url', {'url': target}, config)
                assert 'read_url' in defs and 'url host is not allowed' in receipt, (defs, receipt)
            assert not private_requests and not reader_requests, (private_requests, reader_requests)
            # A trusted loopback proxy stands in for a public origin. The only
            # address actually contacted is the localhost fixture, and the
            # target literal avoids DNS. It must not receive the second hop.
            def proxy(path, *_):
                if path.endswith('/blocked'):
                    return 302, {'Location': private + '/secret'}, b''
                return 200, {}, b'public check'

            with server(proxy) as (route, proxy_requests):
                env = {'http_proxy': route, 'HTTP_PROXY': route, 'no_proxy': '127.0.0.1'}
                _, bad = ask('read_url', {'url': 'http://93.184.216.34/blocked'}, config, env=env)
                assert 'url host is not allowed' in bad and len(proxy_requests) == 1, (bad, proxy_requests)
                assert not private_requests and not reader_requests
                _, content = ask('read_url', {'url': 'http://93.184.216.34/public'}, config, env=env)
                assert content == '雪'*50000 + '\n\n[Content truncated at 50,000 characters]', len(content)
                assert reader_requests[0][0] == '/nested/http://93.184.216.34/public', reader_requests
            defs, _ = ask('read_url', {'url': private}, config, args=('--search', '--no-web-fetch'))
            assert defs == ['web_search'] and not private_requests and len(reader_requests) == 1


def search_selection():
    for args, expected in [((), set()), (('-s',), {'read_url', 'web_search'}),
                           (('@developer',), {'read_url', 'web_search'}),
                           (('@developer', '--no-search'), set())]:
        with Ask(args=('--tools', 'none', *args), turns=[['OK']], start=.01, gap=.01) as run:
            assert run.finish(timeout=8) == 0, (run.stdout, run.stderr)
            assert set(names(run.requests[0])) == expected, run.requests[0]
    with Chat(args=('--tools', 'none'), turns=[['Web ready']], start=.01, gap=.01) as run:
        run.send('hello\r')
        run.expect('Web ready', timeout=8)
        assert {'read_url', 'web_search'} <= set(names(run.requests[0])), run.requests[0]
        assert run.quit() == 0, run.text[-900:]


def native_search_contract():
    # Go Responses attaches preview before local functions and preserves the
    # fallback Reader when only native search is supported.
    event = {'type': 'response.completed', 'response': {'id': 'response', 'status': 'completed', 'output': []}}
    reply = ('event: response.completed\ndata: ' + json.dumps(event) + '\n\n').encode()
    with TemporaryDirectory() as directory, server(lambda *_: (200, {'Content-Type': 'text/event-stream'}, reply)) as (endpoint, requests):
        home = Path(directory)
        config = home / 'term-llm' / 'config.yaml'
        config.parent.mkdir()
        profile = f'''default_provider: responsesfixture
providers:
  responsesfixture:
    type: openai
    model: fixture
    base_url: {endpoint}/v1
    api_key: fixture-local-key
'''
        env = {'HOME': directory, 'XDG_CONFIG_HOME': directory, 'XDG_DATA_HOME': directory,
               'PATH': '/usr/bin:/bin', 'TERM_LLM_SKIP_UPDATE_CHECK': '1'}
        cases = [('', ['--search'], ['web_search_preview', 'read_url']),
                 ('', ['--search', '--no-native-search'], ['read_url', 'web_search']),
                 ('', ['--search', '--no-web-fetch'], ['web_search_preview']),
                 ('', ['--search', '--no-search'], []),
                 ('    use_native_search: false\n', ['--search'], ['read_url', 'web_search']),
                 ('search:\n  force_external: true\n', ['--search', '--native-search'], ['web_search_preview', 'read_url'])]
        for settings, flags, expected in cases:
            config.write_text(profile + settings)
            run = subprocess.run([str(Path(sys.argv[1]).resolve()), 'ask', *flags, 'Fixture'],
                                 env=env, cwd=home, capture_output=True, timeout=8)
            assert requests, (run.stdout, run.stderr)
            path, _, payload = requests.pop(0)
            assert path == '/v1/responses' and not requests, requests
            req = json.loads(payload)
            actual = [t['name'] if t['type'] == 'function' else t['type'] for t in req.get('tools', ())]
            assert set(actual) == set(expected), req
            if 'web_search_preview' in expected:
                assert actual[0] == 'web_search_preview', req
            assert 'term_native_search' not in req, req


if __name__ == '__main__':
    search_provider_contract()
    missing_key_fallback()
    exa_default_contract()
    reader_contract()
    search_selection()
    native_search_contract()
    print('OK: search flags, provider requests, and URL safety')
