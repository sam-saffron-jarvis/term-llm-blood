#!/usr/bin/env python3
"""Offline subscription-route differential: named_subscription_parity.py ABS_BINARY go|previous|current.

By default run both PROBE_SCOPE=alias and PROBE_SCOPE=taggedalias, each
covering Grok Responses, Copilot Chat Completions, and Copilot Responses.
Both executables receive the same YAML and ask flags. Go needs one explicit
PTY workspace consent; the Blood CLI uses the fixture working directory.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from tagged_parity import DISCOVERY, SDK_ERROR, SWITCH_ERROR, Journey, egress_sink, go_read, watch_effect
from test_model_switch_guardian import Chat


# The two Copilot aliases have different local/discovered policies and mounts,
# so selecting the right codec alone cannot pass. Route names also differ from
# provider IDs: Go binds the primary route by its owning provider ID.
PROFILES = (
    ('lab-grok', 'grok', 'grok-4.6', 'responses'),
    ('lab-copilot-chat', 'copilot', 'gpt-4.1', 'chat/completions'),
    ('lab-copilot-responses', 'copilot', 'gpt-5.4', 'responses'),
)
SCOPES = ('alias', 'taggedalias')


class AliasedJourney(Journey):
    def __init__(self, binary, selection, scope, sink, gap=''):
        name, kind, model, wire = selection
        super().__init__(binary, (kind, model, wire, ''), scope == 'taggedalias', sink, gap)
        self.name = name
        self.mounts = {alias: (self.mount if alias == name else f'/scoped/{uuid4().hex}/nested/')
                       for alias, *_ in PROFILES}
        self.parts = ('Current scoped read: ', uuid4().hex)

    def _setup(self, root):
        super()._setup(root)
        config, proxy = self.config.read_text(encoding='utf-8').split('\nproxy:\n', 1)
        # Start with another alias as the default; only the explicit exact
        # selection may determine the mounted profile for this ask.
        default = next(alias for alias, *_ in PROFILES if alias != self.name)
        config = config.replace(f'default_provider: {self.name}\n', f'default_provider: {default}\n', 1)
        for alias, kind, model, _ in PROFILES:
            if alias != self.name:
                config += f'\n  {alias}:\n    type: {kind}\n    model: {model}\n    allowed_models: [{model}]'
        providers = json.dumps([alias for alias, *_ in PROFILES])
        selection = f'  providers: [{self.name}]\n'
        if self.gap == 'canonical selection only':
            proxy = proxy.replace(selection, f'  providers: [{self.provider}]\n')
        elif self.gap == 'direct canonical profile':
            proxy = proxy.replace(selection, f'  direct: [{self.provider}]\n')
        else:
            proxy = proxy.replace(selection, f'  providers: {providers}\n')
        self.config.write_text(config + '\nproxy:\n' + proxy, encoding='utf-8')

    def discovery(self):
        return {'revision': 1, 'providers': [
            {'id': alias, 'family': 'inference',
             'config': {'allowed_models': self.allowed if alias == self.name else [model]},
             'routes': [{'name': alias + '-route', 'profile': kind,
                         'local_prefix': self.mounts[alias], 'websocket': False}]}
            for alias, kind, model, _ in PROFILES
        ]}


def drive(binary, mode, selection, scope, gap=''):
    with egress_sink() as (sink, blocked), AliasedJourney(binary, selection, scope, sink, gap) as fx:
        with watch_effect(fx.note, opens=True) as drain:
            if mode == 'go':
                shown = go_read(fx)
            else:
                run = subprocess.run(fx.argv(), cwd=fx.workspace, env=fx.env,
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
                shown = run.stdout + run.stderr
            hits = drain()
        fx.assert_clean()
        fx.only_cli()
        assert not blocked, 'unexpected public catalog, direct connection or external fallback'
        assert not any(value in shown for value in (fx.token, fx.witness, fx.unrequested))
        assert fx.note.read_text(encoding='utf-8') == fx.original
        if mode == 'previous' or gap:
            assert run.returncode == 1 and not run.stdout, 'expected SDK-only refusal'
            try:
                error = json.loads(run.stderr)
            except ValueError:
                raise AssertionError('expected a structured SDK adapter error') from None
            assert error == SDK_ERROR, 'unexpected SDK adapter error'
            assert not fx.trace and not fx.bodies and not hits, 'SDK-only refusal attempted work'
            result = 'SDK required before HTTP or file read'
            if mode == 'current' and gap in {'canonical selection only', 'direct exception',
                                         'direct canonical profile', 'file reference',
                                         'ambiguous YAML tag', 'no selections'}:
                listing = subprocess.run([fx.cli, 'models', '-p', fx.name, '--json'],
                                         cwd=fx.workspace, env=fx.env, stdin=subprocess.DEVNULL,
                                         capture_output=True, text=True, timeout=6)
                assert listing.returncode == 1 and not listing.stdout
                assert listing.stderr.strip() == 'term-llm: model discovery failed; check provider configuration or use --stale'
                fx.assert_clean()
                fx.only_cli()
                assert not blocked and not fx.trace, 'unsupported named catalog performed HTTP'
                result += '; listing also refused before HTTP'
        else:
            expected = [('GET', DISCOVERY)]
            if fx.lookup:
                expected.append(('GET', fx.mount + 'models'))
            assert fx.trace == expected + [fx.post, fx.post], 'wrong discovery/catalog/inference sequence'
            assert len(fx.bodies) == 2 and hits and all(mask == 0x20 for mask in hits), 'missing real read'
            if mode != 'go':
                assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), 'incomplete SSE text'
            catalog = ' + mounted catalog' if fx.lookup else ''
            consent = ' (one-session workspace consent)' if mode == 'go' else ''
            result = f'discovery{catalog} + 2 exact-mount POSTs; matched bearer and real read receipt{consent}'
        print(f'OK {mode} {scope}: {fx.name}:{fx.model} ({fx.provider} /{fx.wire})'
              f'{" " + gap if gap else ""}: {result}')


def live_rebind(binary, selection, scope):
    with egress_sink() as (sink, blocked), AliasedJourney(binary, selection, scope, sink, 'live rebind') as fx:
        args = [str(fx.cli), 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'local:fixture-local']
        env = dict(fx.env, TERM='xterm-256color')
        target = f'{fx.name}:{fx.model}'
        with Chat(args, env, fx.workspace) as tty:
            tty.expect('Type a message', idle_model='fixture-local', timeout=5)
            tty.send('/model ' + target)
            tty.expect(SWITCH_ERROR, timeout=5)
            tty.quit()
        # The UI allows same-key model selection, but it must not turn the
        # startup binding into live inference authority for another selector.
        args[-1] = target
        with Chat(args, env, fx.workspace) as tty:
            tty.expect('Type a message', idle_model=fx.model, timeout=5)
            tty.send('/model ' + target + '-high')
            tty.expect('Model: ' + target + '-high', timeout=5)
            tty.send('Do not reuse the scoped startup binding.')
            tty.expect(SDK_ERROR['message'], timeout=5)
            tty.quit()
        fx.only_cli()
        assert not blocked and not fx.trace, 'live rebind attempted HTTP'
        print(f'OK current {scope}: {target}: cross-provider and same-key rebinds are gated before HTTP')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an absolute path to an executable')
    scope = os.environ.get('PROBE_SCOPE')
    if scope is not None and scope not in SCOPES:
        parser.error('PROBE_SCOPE must be alias or taggedalias (omit it to run both)')
    for selected_scope in (SCOPES if scope is None else (scope,)):
        for selection in PROFILES:
            drive(args.binary, args.mode, selection, selected_scope)
        if args.mode == 'current':
            # Version-specific SDK boundaries, not evergreen limitations.
            for selection in PROFILES[:2]:
                gaps = ['fast', 'mapped models', 'exact URL', 'file reference',
                        'no selections', 'canonical selection only', 'direct exception', 'direct canonical profile']
                if selected_scope == 'taggedalias':
                    gaps.append('ambiguous YAML tag')
                for gap in gaps:
                    drive(args.binary, args.mode, selection, selected_scope, gap)
                live_rebind(args.binary, selection, selected_scope)


if __name__ == '__main__':
    main()
