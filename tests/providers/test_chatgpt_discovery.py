#!/usr/bin/env python3
"""Fail-closed ChatGPT discovery for text chat: unsafe or duplicate routes must not POST."""

import copy
import json

from chatgpt_driver import GPT


PROMPT = 'Say hello.'
MARKER = 'synthetic-gpt-discovery-body-must-not-be-echoed'


def assert_rejected(g, result, case):
    assert not g.requests, (case, 'unexpected POST', g.requests)
    assert result.returncode > 0, (case, result.returncode, result.stderr)
    assert result.stdout == b'', (case, result.stdout)
    assert result.stderr.strip(), (case, 'missing diagnostic')
    assert g.gets >= 1, (case, 'discovery not requested', g.gets)
    for stream in (result.stdout, result.stderr):
        assert g.token.encode() not in stream, (case, 'credential leaked')
        assert MARKER.encode() not in stream, (case, 'discovery body leaked')


def reject(g, case, mutate):
    catalog = copy.deepcopy(g.discovery)
    providers = catalog['providers']
    chatgpt = next(p for p in providers if p.get('id') == 'chatgpt')
    route = next(r for r in chatgpt['routes'] if r.get('profile') == 'chatgpt')
    route['name'] = MARKER
    mutate(catalog, providers, chatgpt, route)
    g.discovery = catalog
    assert_rejected(g, g.run('ask', PROMPT), case)


# The fixture must work when discovery exposes one safe ChatGPT inference route.
with GPT() as g:
    result = g.run('ask', PROMPT)
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert b'HELLO-GPT' in result.stdout, result.stdout
    assert g.gets >= 1, g.gets
    assert len(g.requests) == 1, len(g.requests)
    body = g.requests[0]
    assert body.get('model') == 'gpt-6.2-sol', body.get('model')
    assert body.get('reasoning', {}).get('effort') == 'medium', body.get('reasoning')
    assert body.get('stream') is True and body.get('store') is False, body
    assert g.token not in json.dumps(body), 'credential sent in prompt'
    for stream in (result.stdout, result.stderr):
        assert g.token.encode() not in stream, 'credential leaked'

# Missing, mismatched and duplicate ChatGPT providers/routes fail closed.
with GPT() as g:
    reject(g, 'empty providers', lambda c, p, cp, r: c.__setitem__('providers', []))

with GPT() as g:
    reject(g, 'wrong profile', lambda c, p, cp, r: r.__setitem__('profile', 'chatgpt-backend'))

with GPT() as g:
    reject(g, 'wrong provider family', lambda c, p, cp, r: cp.__setitem__('family', 'media'))

with GPT() as g:
    reject(g, 'duplicate ChatGPT provider',
           lambda c, p, cp, r: p.append(copy.deepcopy(cp)))

def duplicate_route(catalog, providers, chatgpt, route):
    extra = copy.deepcopy(route)
    extra['name'] = MARKER
    extra['local_prefix'] = '/fixture/chatgpt-second/'
    chatgpt['routes'].append(extra)

with GPT() as g:
    reject(g, 'duplicate ChatGPT route', duplicate_route)

def duplicate_prefix_other_provider(catalog, providers, chatgpt, route):
    providers.append({
        'id': 'other',
        'family': 'inference',
        'routes': [{'name': MARKER, 'profile': 'future',
                    'local_prefix': route['local_prefix']}],
    })

with GPT() as g:
    reject(g, 'duplicate route prefix from another provider', duplicate_prefix_other_provider)

# Unsafe local prefixes must be rejected before any POST.
for case, prefix in (
    ('empty prefix', ''),
    ('root prefix', '/'),
    ('missing trailing slash', '/fixture/chatgpt'),
    ('double slash', '//fixture/chatgpt/'),
    ('inner double slash', '/fixture//chatgpt/'),
    ('dotdot traversal', '/fixture/chatgpt/../other/'),
    ('encoded traversal', '/fixture/chatgpt/%2e%2e/other/'),
    ('query in prefix', '/fixture/chatgpt/?x=/'),
    ('fragment in prefix', '/fixture/chatgpt/#x/'),
    ('backslash in prefix', '/fixture/chatgpt\\other/'),
    ('reserved proxy prefix', '/_proxy/client/'),
    ('reserved health prefix', '/healthz/a/'),
    ('reserved assets prefix', '/assets/a/'),
    ('non-ASCII prefix', '/雪/'),
    ('space in prefix', '/fixture/chat gpt/'),
):
    with GPT() as g:
        reject(g, case,
               lambda c, p, cp, r, value=prefix: r.__setitem__('local_prefix', value))

print('OK: ChatGPT discovery fails closed without a POST for unsafe or duplicate routes')
