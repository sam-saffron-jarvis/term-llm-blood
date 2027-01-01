#!/usr/bin/env python3
"""Offline scoped effort differential: scoped_effort_parity.py ABS_BINARY go|previous|current.

The same scoped Go configuration, anonymous public metadata and streamed reply
are used in every mode. Each launch copies just the CLI; no SDK is installed
beside it or on PATH. This tests loopback transport, not a live service.
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

sys.dont_write_bytecode = True
from scoped_parity import scoped_switches, check_public, public_origin
from opencode_fixture import OC, answer, gem, msg, resp


DISCOVERY = '/_proxy/client/v2/providers'
MOUNT = '/fixture/oc'
PROMPT = 'Check the synthetic delegated selector.'
REPLY = 'Delegated selector proof complete.'
SDK_ERROR = {'event': 'error', 'message': 'could not launch the provider SDK adapter'}
SCOPED_MISS = {'event': 'error', 'message': 'OpenCode Go model is not available on the delegated mount'}
RESERVED = ('beam cat claude crouton deepseek gemini glm gpt grok hungerg hy iceman kimi longcat '
            'mimo minimax muse qwen space step subq').split()
PROTOCOLS = {
    'chat': ('@ai-sdk/openai-compatible', '/chat/completions', answer),
    'responses': ('@ai-sdk/openai', '/responses', resp),
    'gemini': ('@ai-sdk/google', '/gemini/models/{model}:streamGenerateContent?alt=sse', gem),
    'messages': ('@ai-sdk/anthropic', '/messages/v1/messages', msg),
}
EFFORT = ({'type': 'effort', 'values': ['low', 'medium', 'high']},)
BUDGET = ({'type': 'budget_tokens', 'min': 1200, 'max': 3000},)


@dataclass(frozen=True)
class Case:
    label: str
    protocol: str
    model: str
    selected: str
    options: tuple
    effort: str = ''
    budget: int = 0
    limit: int = 4096
    requested: int = 0
    output: int = 0
    extra_available: tuple = ()
    previous_outcome: str = 'sdk'


CASES = (
    # Original OC_PROOF_SUFFIX=-high matrix. Only the base is in /models.
    Case('high-chat', 'chat', 'future-fixture-44', 'future-fixture-44-high', EFFORT, effort='high'),
    Case('high-responses', 'responses', 'catalog-responses-44', 'catalog-responses-44-high', EFFORT, effort='high'),
    Case('high-gemini', 'gemini', 'catalog-gemini-44', 'catalog-gemini-44-high', BUDGET, budget=1500),
    Case('high-messages', 'messages', 'catalog-messages-44', 'catalog-messages-44-high', BUDGET,
         budget=1500, output=4096),
    # A declared nonstandard effort must win over a static suffix vocabulary.
    # A budget row preceding an effort row does not get precedence in Go.
    Case('normalized-declared', 'responses', 'Quarry-63/Lab:rev', 'qUARRY-63/lAB:rev-ThOROUGH',
         BUDGET + ({'type': 'effort', 'values': [' ', ' ThOROUGH ', 'thorough']},),
         effort='thorough', limit=2400, requested=3000, output=2400, previous_outcome='scoped-miss'),
    # Go caps the budget to output minus one, and high honors a minimum only
    # up to this cap. Test both thinking output fields against real HTTP.
    Case('max-output-cap', 'gemini', 'quarry-budget-77', 'quarry-budget-77-Max', BUDGET,
         budget=1900, limit=1901, requested=6000, output=1901),
    Case('min-above-cap', 'messages', 'quarry-budget-79', 'quarry-budget-79-HiGH',
         ({'type': 'budget_tokens', 'min': 2100, 'max': 32000},), budget=1799,
         limit=1800, requested=4000, output=1800),
    # The same explicit output ceiling caps Messages' request-time thinking
    # budget at max_tokens - 1 but does not cap the Gemini thinking budget.
    Case('small-request-gemini', 'gemini', 'quarry-budget-85', 'quarry-budget-85-high', BUDGET,
         budget=1500, requested=25, output=25),
    Case('small-request-messages', 'messages', 'quarry-budget-85', 'quarry-budget-85-high', BUDGET,
         budget=24, requested=25, output=25),
    Case('minimal-request-messages', 'messages', 'quarry-budget-85', 'quarry-budget-85-high', BUDGET,
         requested=1, output=1),
    Case('declared-messages', 'messages', 'quarry-effort-86', 'quarry-effort-86-high', EFFORT,
         effort='high', output=4096),
    Case('declared-gemini', 'gemini', 'quarry-effort-87', 'quarry-effort-87-XHIGH',
         ({'type': 'effort', 'values': [' Xhigh ']},), effort='HIGH'),
    Case('declared-max-responses', 'responses', 'quarry-effort-88', 'quarry-effort-88-MAX',
         ({'type': 'effort', 'values': [' max ']},), effort='max'),
    Case('default-budget-max', 'messages', 'quarry-budget-89', 'quarry-budget-89-max',
         ({'type': 'budget_tokens'},), budget=31999, limit=0, output=32000),
    # Exact availability beats splitting even if the competing base advertises
    # the same effort and would take a different protocol.
    Case('literal-wins', 'responses', 'quarry-literal-81-high', 'quarry-literal-81-high', EFFORT,
         extra_available=('quarry-literal-81',)),
    Case('plain-control', 'chat', 'future-fixture-44', 'future-fixture-44', EFFORT, previous_outcome='native'),
)


def configure(f, case, mirror, public):
    npm = PROTOCOLS[case.protocol][0]
    models = {case.model: {'id': case.model, 'provider': {'npm': npm},
                           'limit': {'output': case.limit}, 'reasoning_options': case.options}}
    for item in case.extra_available:
        models[item] = {'id': item, 'provider': {'npm': PROTOCOLS['chat'][0]},
                        'reasoning_options': EFFORT}
    public['opencode-go'] = {'npm': '@ai-sdk/openai-compatible', 'models': models}
    f.catalog = {'data': [{'id': item} for item in models]}
    # Keep exact allow-list entries here so the comparison measures routing,
    # not any difference in ambient permissions or alias/variant policy.
    allowed = sorted({case.model, case.selected, *case.extra_available})
    f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {json.dumps(case.model)}
    base_url: "{f.url}/blocked-direct"
    allowed_models: {json.dumps(allowed)}
proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [opencode-go]
''', encoding='utf-8')
    f.config.chmod(0o600)
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=mirror,
                 NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')


def invoke(f, case, provider='opencode-go'):
    flags = ['--max-output-tokens', str(case.requested)] if case.requested else []
    return subprocess.run(
        [str(f.binary), 'ask', '--text', '--no-session', '--skills', 'none', '--no-search',
         '--approval', 'prompt', *flags, '-p', f'{provider}:{case.selected}', PROMPT],
        cwd=f.root, env=f.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=8,
    )


def verify_copy(f, binary):
    assert list(f.binary.parent.iterdir()) == [f.binary]
    assert not f.binary.is_symlink() and not f.binary.samefile(binary)


def check_scoped(f, case, public_requests):
    protocol = case.protocol
    path = MOUNT + PROTOCOLS[protocol][1].format(model=quote(case.model, safe=':'))
    trace = [(event['method'], event['path']) for event in f.requests]
    assert trace == [('GET', DISCOVERY), ('GET', MOUNT + '/models'), ('POST', path)], trace
    check_public(public_requests, f.token)
    assert PROMPT not in str(public_requests[0][2])
    discovery, models, post = f.requests
    assert discovery['body'] is None and models['body'] is None
    for req in (discovery, models):
        assert req['headers'].get('authorization') == 'Bearer ' + f.token
    for req in (models, post):
        assert req['headers'].get('x-opencode-client') == 'term-llm'
        assert req['headers'].get('x-opencode-session', '').strip()
    headers, body = post['headers'], post['body']
    assert headers.get('content-type', '').split(';')[0] == 'application/json'
    assert isinstance(body, dict) and f.token not in json.dumps(body)
    if protocol == 'messages':
        assert headers.get('x-api-key') == f.token and headers.get('anthropic-version')
    else:
        assert headers.get('authorization') == 'Bearer ' + f.token
    if protocol == 'gemini':
        assert 'model' not in body and headers.get('x-goog-api-key') == f.token
        user, = [turn for turn in body['contents'] if turn.get('role') == 'user']
        assert user['parts'] == [{'text': PROMPT}]
    else:
        assert body['model'] == case.model and body['stream'] is True
        container = 'input' if protocol == 'responses' else 'messages'
        user, = [turn for turn in body[container] if turn.get('role') == 'user']
        content = user['content']
        if isinstance(content, list):
            assert all(part.get('type') in ('text', 'input_text') for part in content)
            content = ''.join(part['text'] for part in content)
        assert content == PROMPT
    if protocol == 'responses':
        assert body.get('store') is False and 'previous_response_id' not in body

    # Require the protocol-specific representation, not just a reply from a
    # permissive SSE fixture. Another representation may not accompany it.
    fields = {'reasoning_effort', 'reasoning', 'thinking', 'generationConfig', 'output_config'}
    wire = {}
    if protocol == 'chat' and case.effort:
        wire['reasoning_effort'] = case.effort
    if protocol == 'responses' and case.effort:
        wire['reasoning'] = {'effort': case.effort, 'summary': 'auto'}
    if protocol == 'messages' and case.budget:
        wire['thinking'] = {'type': 'enabled', 'budget_tokens': case.budget}
        assert type(body.get('thinking', {}).get('budget_tokens')) is int
    if protocol == 'messages' and case.effort:
        wire['output_config'] = {'effort': case.effort}
    if protocol == 'gemini':
        config = {'thinkingConfig': {'thinkingLevel': case.effort} if case.effort else {'thinkingBudget': case.budget}}
        if case.output:
            config['maxOutputTokens'] = case.output
        wire['generationConfig'] = config
        if case.budget:
            assert type(body.get('generationConfig', {}).get('thinkingConfig', {}).get('thinkingBudget')) is int
    assert {field: body[field] for field in fields & body.keys()} == wire, (case.label, body)
    if protocol != 'gemini' and case.output:
        key = 'max_output_tokens' if protocol == 'responses' else 'max_tokens'
        assert type(body.get(key)) is int and body[key] == case.output, (case.label, body)
        wire[key] = case.output
    return path, wire


def check_sdk(f, result, public_requests, script):
    assert result.returncode == 1 and not result.stdout, result
    assert json.loads(result.stderr) == SDK_ERROR, result.stderr
    assert not (f.requests or public_requests) and f.turns == [script], 'SDK sibling performed I/O'


def run_case(binary, mode, case):
    public = {}
    with OC(binary) as f, public_origin(public) as (mirror, requests):
        verify_copy(f, binary)
        configure(f, case, mirror, public)
        script = PROTOCOLS[case.protocol][2](REPLY)
        f.turns = [script]
        result = invoke(f, case)
        if mode == 'previous' and case.previous_outcome != 'native':
            if case.previous_outcome == 'scoped-miss':
                assert result.returncode == 1 and not result.stdout, result
                assert json.loads(result.stderr) == SCOPED_MISS, result.stderr
                assert [(r['method'], r['path']) for r in f.requests] == [
                    ('GET', DISCOVERY), ('GET', MOUNT + '/models')]
                assert not requests and f.turns == [script], 'scoped miss fell through to public or inference'
                print(f'OK previous {case.label}: scoped miss before public metadata or inference')
            else:
                check_sdk(f, result, requests, script)
                print(f'OK previous {case.label}: SDK required before HTTP')
            return
        assert result.returncode == 0 and result.stdout.strip() == REPLY and not f.turns, (case.label, result)
        path, wire = check_scoped(f, case, requests)
        detail = ' '.join(f'{key}={json.dumps(value, separators=(",", ":"))}' for key, value in wire.items())
        change = 'existing control' if case.previous_outcome == 'native' else 'current build differential'
        print(f'OK {mode} {case.label} ({change}): POST {path}; model={case.model}; {detail or "no effort"}; reply verified')


def candidate_gaps(binary):
    # Version-specific gaps, not permanent tests against future native work.
    case = CASES[1]
    for gap in ('tagged proxy', 'configured models', 'aliased provider key', 'file token'):
        public = {}
        with OC(binary) as f, public_origin(public) as (mirror, requests):
            verify_copy(f, binary)
            configure(f, case, mirror, public)
            cfg = f.config.read_text(encoding='utf-8')
            provider = 'opencode-go'
            if gap == 'tagged proxy':
                cfg += '  tag: synthetic-tag\n'
            elif gap == 'configured models':
                cfg = cfg.replace('    allowed_models:', f'    models: [{case.model}]\n    allowed_models:')
            elif gap == 'aliased provider key':
                provider = 'fixture-go'
                cfg = (cfg.replace('  opencode-go:', f'  {provider}:')
                       .replace('default_provider: opencode-go', f'default_provider: {provider}')
                       .replace('providers: [opencode-go]', f'providers: [{provider}]'))
            else:
                token = f.config.parent / 'synthetic-token'
                token.write_text(f.token + '\n', encoding='utf-8')
                token.chmod(0o600)
                cfg = cfg.replace(f.token, token.as_uri())
            f.config.write_text(cfg, encoding='utf-8')
            script = resp(REPLY)
            f.turns = [script]
            check_sdk(f, invoke(f, case, provider), requests, script)
        print(f'OK current gap ({gap}): SDK required before HTTP')


def candidate_unadvertised(binary, suffix, options):
    # Go may choose generic Chat for a known suffix missing from an effort
    # declaration. The current build does not recast a Responses model after scoped lookup.
    case = Case('unadvertised', 'responses', 'catalog-responses-44', 'catalog-responses-44-' + suffix, options)
    public = {}
    with OC(binary) as f, public_origin(public) as (mirror, requests):
        verify_copy(f, binary)
        configure(f, case, mirror, public)
        script = resp(REPLY)
        f.turns = [script]
        result = invoke(f, case)
        assert result.returncode == 1 and not result.stdout, result
        assert json.loads(result.stderr) == SCOPED_MISS, result.stderr
        assert [(r['method'], r['path']) for r in f.requests] == [
            ('GET', DISCOVERY), ('GET', MOUNT + '/models')]
        check_public(requests, f.token)
        assert f.turns == [script] and not f.posts
    print(f'OK current boundary: no route change for unadvertised {suffix}')


def candidate_reserved(binary):
    # Even exact local approval and scoped availability cannot make unknown
    # IDs in pinned families eligible for native discovery in this version.
    public = {}
    with OC(binary) as f, public_origin(public) as (mirror, requests):
        verify_copy(f, binary)
        for family in RESERVED:
            for separator in ('-', ''):
                model = family.upper() + separator + '71.9-evaluation'
                for selected in (model, model + '-high'):
                    case = Case('reserved', 'responses', model, selected, EFFORT,
                                extra_available=(selected,) if selected != model else ())
                    configure(f, case, mirror, public)
                    script = resp(REPLY)
                    f.turns = [script]
                    try:
                        check_sdk(f, invoke(f, case), requests, script)
                    except AssertionError as error:
                        raise AssertionError(selected, *error.args) from error
    print(f'OK current gap: {len(RESERVED)} reserved families; ordinary and effort IDs stay off native HTTP')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    opts = parser.parse_args()
    if not opts.binary.is_absolute() or not opts.binary.is_file():
        parser.error('binary must be an existing absolute executable path')
    for case in CASES:
        run_case(opts.binary, opts.mode, case)
    if opts.mode == 'current':
        candidate_gaps(opts.binary)
        candidate_unadvertised(opts.binary, 'max', EFFORT)
        candidate_unadvertised(opts.binary, 'high', ({'type': 'effort', 'values': ['medium']},))
        candidate_reserved(opts.binary)
        scoped_switches(opts.binary)


if __name__ == '__main__':
    main()
