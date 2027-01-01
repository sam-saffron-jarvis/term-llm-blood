#!/usr/bin/env python3
"""OpenCode Go proxy discovery must fail closed for both ask and models."""

import sys
from copy import deepcopy

from opencode_fixture import OC, answer


DISCOVERY = '/_proxy/client/v2/providers'
ASK = ('ask', '--text', '--no-spinner', '-p',
       'opencode-go:deepseek-v4.1-flash-max', 'Hello')
MODELS = ('models', '-p', 'opencode-go', '--json')
BODY_MARKER = 'a12-synthetic-discovery-body-must-not-be-echoed'
ANSWER = 'a12-discovery-answer'


def request_paths(f):
    return [(request['method'], request['path']) for request in f.requests]


def reject(binary, case, change, *, status=200):
    with OC(binary) as f:
        f.discovery_status = status
        f.discovery['diagnostic'] = BODY_MARKER
        change(f.discovery)
        # If discovery is wrongly accepted, the fixture can answer inference.
        f.turns.append(answer(ANSWER))
        for command in (ASK, MODELS):
            start = len(f.requests)
            result = f.run(*command)
            label = (case, command[0])
            # Check the full trace, not just POSTs: a guessed local route or
            # fallback /models GET must also fail the test, even if it got 404.
            trace = request_paths(f)[start:]
            assert trace == [('GET', DISCOVERY)], (label, trace)
            assert not f.posts, (label, 'unexpected inference POST')
            assert result.returncode > 0, (label, result.returncode)
            assert not result.stdout.strip(), (label, 'unexpected stdout')
            assert result.stderr.strip(), (label, 'missing diagnostic')
            for stream in (result.stdout, result.stderr):
                assert f.token not in stream, (label, 'proxy token leaked')
                assert BODY_MARKER not in stream, (label, 'discovery body leaked')


def provider(doc):
    return doc['providers'][0]


def duplicate_prefix(doc):
    other = deepcopy(provider(doc))
    other['id'] = 'unrelated-provider'
    other['routes'][0].update(name='unrelated-route', profile='unrelated-profile')
    doc['providers'].append(other)


def main(binary):
    # Positive controls keep an unrelated config/fixture failure from passing.
    with OC(binary) as f:
        f.turns.append(answer(ANSWER))
        result = f.run(*ASK)
        assert result.returncode == 0, result.stderr
        assert ANSWER in result.stdout, result.stdout
        result = f.run(*MODELS)
        assert result.returncode == 0, result.stderr
        assert 'deepseek-v4-pro' in result.stdout, result.stdout
        assert request_paths(f) == [
            ('GET', DISCOVERY), ('POST', '/fixture/oc/chat/completions'),
            ('GET', DISCOVERY), ('GET', '/fixture/oc/models'),
        ], request_paths(f)

    reject(binary, 'failed v2 discovery with otherwise valid document',
           lambda doc: None, status=503)
    reject(binary, 'malformed v2 providers field',
           lambda doc: doc.update(providers={}))
    reject(binary, 'duplicate opencode-go provider',
           lambda doc: doc['providers'].append(deepcopy(provider(doc))))
    reject(binary, 'duplicate mount across providers', duplicate_prefix)
    reject(binary, 'unknown provider with plausible opencode-go route',
           lambda doc: provider(doc).update(id='unknown-provider'))
    reject(binary, 'opencode-go with unexpected family',
           lambda doc: provider(doc).update(family='media'))

    for mount in ('/fixture/oc', '/fixture/oc/../other/',
                  '/fixture/oc/%2e%2e/other/', '/_proxy/client/'):
        reject(binary, f'unsafe mount {mount!r}',
               lambda doc: provider(doc)['routes'][0].update(local_prefix=mount))

    print('OK: OpenCode Go discovery rejects invalid routes without inference or fallback')


if __name__ == '__main__':
    main(sys.argv[1])
