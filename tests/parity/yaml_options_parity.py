#!/usr/bin/env python3
"""Offline YAML options executable differential: yaml_options_parity.py ABS_BINARY go|previous|current.

Each case uses a fresh standalone executable copy and disposable loopback
origins. This verifies specific native transports, not a live service.
"""

import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from scoped_effort_parity import (CASES, PROTOCOLS, REPLY, check_scoped, check_sdk, configure,
                        invoke, public_origin, verify_copy)
from opencode_tls_fixture import scoped_tls
from opencode_fixture import OC
from test_grok_journey import egress_sink


WIRES = (CASES[-1], CASES[1])  # Chat plain, Responses effort suffix.
TAG = 'Lab_1.west-2'
TAGGABLE_TOKEN = 'sk-tlp-' + '0123456789abcdef' * 4
NATIVE_CASES = ('ordinary', 'models', 'tag', 'tag+models', 'file+https')


def edit_config(f, case, option, mirror, public):
    tagged = option in {'tag', 'tag+models'}
    if tagged:
        f.token = TAGGABLE_TOKEN
    configure(f, case, mirror, public)
    f.env.pop('TERM_LLM_CONFIG', None)  # Let both CLIs discover the standard path.
    cfg = f.config.read_text(encoding='utf-8')
    private = [f.token]
    if option in {'models', 'tag+models'}:
        model = json.dumps(case.model)
        line = (f'    models: [{model}]\n' if option == 'models' else
                f'    models:\n      - {model}\n')
        cfg = cfg.replace('    allowed_models:', line + '    allowed_models:')
    elif option == 'mapped-models':
        cfg = cfg.replace('    allowed_models:',
                          f'    models: [{{id: {json.dumps(case.model)}}}]\n    allowed_models:')
    if tagged:
        cfg += f'  tag: {TAG}\n'
        f.token += '.' + TAG
        private.extend((TAG, f.token))
    if option in {'file+https', 'file+http'}:
        token_file = f.config.parent / 'synthetic-token'
        token_file.touch(mode=0o600, exist_ok=False)
        token_file.write_text(f.token + '\n', encoding='ascii')
        cfg = cfg.replace(f.token, token_file.as_uri())
        private.extend((str(token_file), token_file.as_uri()))
    provider = 'opencode-go'
    if option == 'alias':
        provider = 'opencodelab'
        cfg = cfg.replace('opencode-go', provider).replace(f'type: {provider}', 'type: opencode-go')
        upstream, = f.discovery['providers']
        route, = upstream['routes']
        upstream['id'] = provider
        route['name'] = provider
    f.config.write_text(cfg, encoding='utf-8')
    return provider, private


def fixture(binary, option):
    if option == 'file+https':
        return scoped_tls(binary)
    return OC(binary)


def drive(binary, mode, case, option, *, requires_sdk=False):
    public = {}
    with fixture(binary, option) as f, public_origin(public) as (mirror, public_requests), \
            egress_sink() as (sink, blocked):
        provider, private = edit_config(f, case, option, mirror, public)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            f.env[key] = f.env[key.lower()] = sink
        verify_copy(f, binary)
        script = PROTOCOLS[case.protocol][2](REPLY)
        f.turns = [script]
        result = invoke(f, case, provider)
        verify_copy(f, binary)
        assert not blocked, 'unexpected external fallback'
        assert not any(secret in result.stdout + result.stderr for secret in private), 'private value in CLI output'
        if requires_sdk:
            check_sdk(f, result, public_requests, script)
            evidence = 'SDK required before HTTP'
        else:
            assert result.returncode == 0 and result.stdout.strip() == REPLY and not f.turns, (
                result.returncode, result.stdout, result.stderr, [req['path'] for req in f.requests])
            path, wire = check_scoped(f, case, public_requests)
            _, _, headers, payload = public_requests[0]
            assert not any(secret in str(headers) or secret.encode() in payload for secret in private), (
                'private value in anonymous public metadata request')
            post, = f.posts
            assert not any(secret in json.dumps(post['body']) for secret in private), 'private value in body'
            if case.protocol == 'responses':
                assert 'messages' not in post['body'], 'Responses POST contained Chat messages'
            elif case.protocol == 'chat':
                assert 'input' not in post['body'], 'Chat POST contained Responses input'
            detail = ' '.join(f'{key}={json.dumps(value, separators=(",", ":"))}' for key, value in wire.items())
            evidence = (f'Discovery + scoped models + POST {path}; model={case.model}; '
                        f'{detail or "no reasoning override"}; anonymous metadata + terminal SSE text')
        print(f'OK {mode} {case.protocol} {option}: {evidence}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an existing executable')
    for case in WIRES:
        for option in NATIVE_CASES:
            drive(args.binary, args.mode, case, option,
                  requires_sdk=args.mode == 'previous' and option != 'ordinary')
        # HTTP is not a safe native file-token authority. Go allows it on
        # loopback; candidate policy deliberately retains the SDK sibling.
        drive(args.binary, args.mode, case, 'file+http', requires_sdk=args.mode != 'go')
    # The remaining codecs use different authentication headers. The same
    # scoped attribution must cover those inference requests too.
    for case in (CASES[2], CASES[3]):  # Gemini and Messages
        drive(args.binary, args.mode, case, 'tag+models', requires_sdk=args.mode == 'previous')
    if args.mode == 'current':
        for option in ('alias', 'mapped-models'):
            drive(args.binary, args.mode, WIRES[1], option, requires_sdk=True)


if __name__ == '__main__':
    main()
