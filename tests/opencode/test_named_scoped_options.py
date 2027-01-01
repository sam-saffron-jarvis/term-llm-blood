#!/usr/bin/env python3
"""Verify consolidated named subroutes with a tagged caller token over fixture TLS."""

from pathlib import Path
import secrets
import sys

sys.dont_write_bytecode = True
from scoped_effort_parity import (BUDGET, Case, PROTOCOLS, REPLY, check_scoped, configure, invoke,
                        public_origin, verify_copy)
from opencode_tls_fixture import scoped_tls
from opencode_fixture import OC
import test_named_direct_controls as direct


def exercise(binary, protocol, selection):
    key = 'workbench-' + secrets.token_hex(5)
    model = 'trial-74'
    case = Case('named-budget', protocol, model, model + '-high', BUDGET,
                budget=1500, output=4096 if protocol == 'messages' else 0)
    metadata = {}
    with scoped_tls(binary) as f, public_origin(metadata) as (mirror, public):
        verify_copy(f, binary)
        configure(f, case, mirror, metadata)
        # Keep public metadata exclusively under the canonical type. Neither
        # local list metadata nor a custom route name selects the protocol.
        provider, = f.discovery['providers']
        provider['id'] = key
        provider['routes'][0]['name'] = 'custom-mount'
        secret = 'sk-tlp-' + secrets.token_hex(32)
        token = f.config.parent / 'fixture-token'
        token.touch(mode=0o600)
        token.write_text(secret + '\n', encoding='ascii')
        f.token = secret + '.trial'
        f.config.write_text(f'''default_provider: {key}
provider_discovery: config
providers:
  {key}:
    type: opencode-go
    model: {model}
    models: [{model}, config-only]
    allowed_models: [{model}, {case.selected}]
proxy:
  url: "{f.url}"
  token: "{token.as_uri()}"
  tag: trial
{selection.format(key=key)}''', encoding='utf-8')
        f.turns = [PROTOCOLS[protocol][2](REPLY)]
        result = invoke(f, case, key)
        assert secret not in result.stdout + result.stderr
        assert result.returncode == 0 and result.stdout.strip() == REPLY and not f.turns, result
        check_scoped(f, case, public)
        assert secret not in str(public[0][2])
        verify_copy(f, binary)


def empty_selection(binary):
    # Unlike an omitted allowlist, [] means no proxy. With a supported direct
    # base, the preexisting named path must still use only its own API key.
    model = 'trial-74'
    with OC(binary) as f, direct.Catalog().listen() as trap:
        direct.isolated(f, trap, binary)
        direct.configure(f, trap, 'opencode-go', model)
        with f.config.open('a', encoding='utf-8') as out:
            out.write(f'proxy:\n  url: {trap.origin}\n  token: {direct.PROXY_KEY}\n  providers: []\n')
        f.catalog = {'data': [{'id': model}]}
        result = direct.invoke(f, trap, ['ask', '--text', '--no-session', '--no-search',
                                        '--skills', 'none', '--approval', 'prompt',
                                        '-p', f'{direct.NAME}:{model}', direct.PROMPT])
        assert result.returncode == 0 and result.stdout.strip() == direct.REPLY, result
        direct.trace(f, trap, 'explicit empty selection', [direct.GET, direct.POST], direct.TOKEN)
        assert not f.turns and f.posts[0]['body']['model'] == model


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    exercise(sys.argv[1], 'messages', '  providers: [{key}]\n')
    exercise(sys.argv[1], 'gemini', '')  # Omitted providers: proxy-all.
    empty_selection(sys.argv[1])
    print('PASS: explicit empty selection stays direct; named Messages and Gemini subroutes with scalar models, tagged HTTPS file token and scoped budget')
