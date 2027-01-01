#!/usr/bin/env python3
"""Exercise fail-closed image discovery using only the loopback fixture."""

import json

from image_driver import Image, PNG


PROMPT = 'A blue square on a white background'
DISCOVERY_PATH = '/_proxy/client/v2/providers'


def assert_rejected(h, result, case):
    assert not h.paths, (case, 'unexpected POST paths', h.paths)
    assert not h.posts, (case, 'unexpected POST count', len(h.posts))
    assert result.returncode > 0, (case, result.returncode, result.stderr)
    assert result.stdout == b'', (case, result.stdout)
    assert result.stderr.strip(), (case, 'missing diagnostic')
    assert b'fake-test-only' not in result.stderr, (case, 'credential leaked')
    assert b'saved to:' not in result.stderr.lower(), (case, result.stderr)


def reject_discovery(h, payload, case):
    h.discovery = payload
    result = h.run(PROMPT, '-o', '-')
    assert_rejected(h, result, case)
    assert DISCOVERY_PATH in h.gets, (case, h.gets)
    return result


# Confirm that the same invocation succeeds with a valid discovery response.
with Image() as h:
    result = h.run(PROMPT, '-o', '-')
    assert result.returncode == 0, result.stderr
    assert result.stdout == PNG, result.stdout
    assert DISCOVERY_PATH in h.gets, h.gets
    assert len(h.paths) == len(h.posts) == 1, h.paths

with Image() as h:
    marker = b'synthetic-discovery-body-must-not-be-echoed'
    result = reject_discovery(h, b'{"providers": [' + marker, 'malformed JSON')
    assert marker not in result.stderr, 'malformed discovery body leaked'

# Only mutate the catalog fields involved in selection or path validation.
for case, provider_fields, route_fields in (
    ('no ChatGPT provider', {'id': 'openai'}, {'name': 'openai', 'profile': 'openai'}),
    ('wrong profile on ChatGPT provider', {}, {'profile': 'openai'}),
    ('ChatGPT account route instead of inference', {}, {'profile': 'chatgpt-backend'}),
    ('traversal prefix', {}, {'local_prefix': '/fixture/chatgpt/../other/'}),
    ('escaped traversal prefix', {}, {'local_prefix': '/fixture/chatgpt/%2e%2e/other/'}),
    ('query in prefix', {}, {'local_prefix': '/fixture/chatgpt/?x=/'}),
    ('reserved proxy prefix', {}, {'local_prefix': '/_proxy/client/'}),
):
    with Image() as h:
        catalog = json.loads(h.discovery)
        provider = catalog['providers'][0]
        provider.update(provider_fields)
        provider['routes'][0].update(route_fields)
        reject_discovery(h, json.dumps(catalog).encode(), case)

# Leave the valid ChatGPT catalog and config in place: explicit unsupported
# selections must not silently fall back to the configured ChatGPT provider.
for flags in (('-p', 'openai'), ('--provider', 'venice:model'), ('--provider=gemini',)):
    with Image() as h:
        result = h.run(PROMPT, *flags, '-o', '-')
        assert_rejected(h, result, flags)
        assert not h.gets, (flags, 'unexpected discovery', h.gets)

print('OK: image discovery and explicit unsupported providers fail without a POST')
