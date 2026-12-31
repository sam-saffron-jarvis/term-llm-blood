"""Exercise the default CLI proxy's TypeSafe rewrite and upstream framing."""
import json
import sys

from proxy_fixture import Proxy


def main(binary):
    forced_model = 'jev-1.16.0'
    proxy = Proxy(binary)
    config = proxy.cfg.read_text().replace('openai', 'typesafe')
    config = config.replace("label: Local", "label: Local, family: classification")
    config = config.replace('    local_prefix: /local/', '    local_prefix: /typesafe/')
    config = config.replace(f':{proxy.up.server_port}/v1\n', f':{proxy.up.server_port}\n')
    config = config.replace('    enabled: true', f'    model: {forced_model}\n    enabled: true')
    config = config.replace('    allow: ["GET =/models", "POST =/chat/completions"]',
                            '    allow: ["POST =/v1/systemone", "POST =/v1/other"]')
    proxy.cfg.write_text(config)

    with proxy:
        token = proxy.issue(providers=['typesafe'])['token']
        fields = {'state': 'fixture', 'questions': {}}
        requested = dict(fields, model='synthetic-client-model-that-must-be-replaced')
        cases = [
            ('/v1/systemone', requested, dict(fields, model=forced_model)),
            ('/v1/systemone', fields, dict(fields, model=forced_model)),
            ('/v1/other', requested, requested),
        ]
        for count, (path, payload, expected) in enumerate(cases, start=1):
            status, reply = proxy.api('POST', '/typesafe' + path, payload, token=token)
            assert status == 200, (path, status)
            assert reply == {'echo': expected}, path
            assert len(proxy.seen) == count, path
            method, sent_path, headers, raw = proxy.seen[-1]
            assert (method, sent_path) == ('POST', path)
            assert json.loads(raw) == expected, path
            sent_length = int({key.lower(): val for key, val in headers.items()}['content-length'])
            assert sent_length == len(raw), (path, sent_length, len(raw))
            original = json.dumps(payload).encode('utf-8')
            if path == '/v1/systemone':
                assert sent_length != len(original), (path, sent_length)
            else:
                assert raw == original, path


if __name__ == '__main__':
    main(sys.argv[1])
