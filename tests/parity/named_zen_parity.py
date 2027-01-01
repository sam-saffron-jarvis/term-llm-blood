#!/usr/bin/env python3
"""Offline Zen differential: named_zen_parity.py ABS_BINARY go|previous|current.

The copied executable alone gets the same Go YAML, workspace file and streaming
Chat Completions fixture in every mode. Go additionally needs one-session PTY
consent for the read. No SDK, public catalog, or live service is used.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from web_agent_fixture import receipt, tool_names
from tagged_parity import (
    ARGS, DISCOVERY, PROMPT, SDK_ERROR, Journey, content, egress_sink, go_read, watch_effect,
)
from test_model_switch_guardian import Chat
from test_grok_journey import FixtureHandler


FAMILY = 'zen'
MAIN = 'future-lab-model'
NEIGHBOR = 'other-paid-model'
DIRECT_KEY = 'synthetic-direct-key'
DIRECT_HEADER = 'synthetic-direct-header'


class ZenJourney(Journey):
    def __init__(self, binary, mode, name, selector, wire_model, tagged, sink, *, effort='',
                 listing=False, gap='', deny=''):
        super().__init__(binary, (FAMILY, wire_model, 'chat/completions', effort), tagged, sink)
        self.name, self.selector, self.gap, self.deny = name, selector, gap, deny
        self.mode, self.listing = mode, listing
        self.parts = ('Current paired Zen read: ', uuid4().hex)
        names = {'zen': MAIN, 'zen-lab': MAIN, 'zen-other': NEIGHBOR}
        self.profiles = {n: ([m], self.mount if n == name else '/neighbor/' + uuid4().hex + '/')
                         for n, m in names.items()}
        if name not in self.profiles:
            self.profiles[name] = ([wire_model], self.mount)
        admitted = list(dict.fromkeys([selector, wire_model]))
        self.local = [wire_model] if deny == 'local' else admitted
        discovered = {'wire': [selector], 'selector': [wire_model]}.get(deny, admitted)
        if deny == 'spaced':
            # Absent local rules: Go must honor the discovered literal grant.
            discovered = [wire_model]
        self.profiles[name] = (discovered, self.mount)

    def _setup(self, root):
        # Reuse the disposable CLI/home/loopback setup, but write Zen YAML below.
        super()._setup(root)
        if not self.tag:
            self.token = self.bearer = 'synthetic-opaque-' + uuid4().hex
        default = 'zen-other' if self.name != 'zen-other' else 'zen-lab'
        lines = [f'default_provider: {default}', 'provider_discovery: config', 'providers:']
        for name, (models, _) in self.profiles.items():
            lines += [f'  {name}:', '    type: zen',
                      f'    model: {self.model if name == self.name else models[0]}',
                      f'    base_url: {self.provider_url}/direct-trap/{name}',
                      f'    api_key: {DIRECT_KEY}', f'    headers: {{X-Direct-Only: {DIRECT_HEADER}}}']
            if name != self.name or self.deny != 'spaced':
                lines.append('    allowed_models: ' + json.dumps(self.local if name == self.name else models))
            if name == self.name and self.gap == 'fast':
                lines.append(f'    fast_model: {self.model}')
            if name == self.name and self.gap == 'mapped model':
                lines.append(f'    models: [{{id: {self.model}, alias: fixture-mapped}}]')
        selected = ['zen'] if self.gap == 'canonical grant only' else list(self.profiles)
        lines += ['proxy:', f'  url: {self.provider_url}', f'  token: "{self.token}"',
                  '  providers: ' + json.dumps(selected)]
        if self.tag:
            lines.append(f'  tag: {self.tag}')
        self.config.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def argv(self):
        return [str(self.cli), 'ask', '--text', '--no-session', '--no-search', '--skills', 'none',
                '--approval', 'prompt', '--tools', 'read_file', '-p', f'{self.name}:{self.selector}', PROMPT]

    def discovery(self):
        return {'revision': 1, 'providers': [
            {'id': name, 'family': 'inference', 'config': {'allowed_models': allowed},
             'routes': [{'name': f'route-{i}', 'profile': FAMILY,
                         'local_prefix': mount, 'websocket': False}]}
            for i, (name, (allowed, mount)) in enumerate(self.profiles.items(), 1)
        ]}

    def check_post(self, headers, body):
        turn = len(self.bodies)
        assert turn in (0, 1), 'extra POST'
        assert headers.get_content_type() == 'application/json', 'request is not JSON'
        if self.mode != 'go':
            assert 'text/event-stream' in {part.strip() for part in headers.get('Accept', '').split(',')}, 'SSE not accepted'
        assert body['model'] == self.model and body['stream'] is True, 'wrong wire model or stream flag'
        assert body.get('reasoning_effort') == (self.effort or None), 'wrong effort'
        assert not {'input', 'previous_response_id'} & body.keys(), 'wrong protocol'
        expected_tools = {'read_file', 'manage_workspace'} if self.mode == 'go' else {'read_file'}
        assert tool_names(body) == expected_tools, ('wrong tools', tool_names(body))
        [read] = [t['function'] for t in body['tools'] if t['function']['name'] == 'read_file']
        assert read['parameters']['properties']['path']['type'] == 'string', 'wrong tool schema'
        wire = json.dumps(body)
        assert not any(value in wire for value in (self.token, self.unrequested, DIRECT_KEY, DIRECT_HEADER)), 'private data leaked'
        assert (self.witness in wire) == bool(turn), 'file contents did not match read order'
        messages = body['messages']
        assert [content(row['content']) for row in messages if row.get('role') == 'user'] == [PROMPT], 'wrong prompt'
        if not turn:
            assert not any(row.get('role') == 'tool' or row.get('tool_calls') for row in messages)
        else:
            assert messages[:-2] == self.bodies[0]['messages'], 'history changed on replay'
            assert receipt(messages, self.call_id, 'read_file', ARGS).rstrip('\n') == '2: ' + self.witness

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                call = self.command, self.path
                fx.trace.append(call)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.bearer], 'wrong scoped bearer'
                    assert not any(header in self.headers for header in
                                   ('X-Direct-Only', 'X-Api-Key', 'Proxy-Authorization', 'Cookie', 'Upgrade')), 'direct headers or upgrade'
                    if call == ('GET', DISCOVERY):
                        self.doc(200, fx.discovery())
                    elif call == ('GET', fx.mount + 'models') and fx.listing:
                        self.doc(200, {'data': [{'id': mid} for mid in (fx.model, 'big-pickle', 'fixture-free')]})
                    elif call == fx.post and not fx.listing and not fx.deny:
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 512 * 1024
                        body = json.loads(self.rfile.read(size))
                        fx.check_post(self.headers, body)
                        events = fx.stream(len(fx.bodies))
                        fx.bodies.append(body)
                        self.reply(200, 'text/event-stream', events)
                    else:
                        raise AssertionError('wrong mount or unexpected operation')
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command}: {exc or type(exc).__name__}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_DELETE = do_PATCH = route

        return Peer


def drive(binary, mode, name, selector, model, *, tagged=False, effort='', listing=False, gap='', deny=''):
    with egress_sink() as (sink, blocked), ZenJourney(binary, mode, name, selector, model, tagged, sink,
                                                     effort=effort, listing=listing, gap=gap, deny=deny) as fx:
        argv = ([str(fx.cli), 'models', '-p', name, '--json'] if listing else fx.argv())
        if gap == 'catalog refresh':
            argv.append('--refresh')
        needs_sdk = (mode == 'previous' and name != FAMILY) or gap not in ('', 'catalog refresh')
        with watch_effect(fx.note, opens=True) as drain:
            if mode == 'go' and not listing and not deny:
                shown = go_read(fx)
                run = subprocess.CompletedProcess(argv, 0, shown, '')
            else:
                run = subprocess.run(argv, cwd=fx.workspace, env=fx.env, stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=9)
            hits = drain()
        shown = run.stdout + run.stderr
        fx.assert_clean()
        fx.only_cli()
        assert not blocked, 'unexpected external egress or public catalog request'
        assert not any(value in shown for value in (fx.token, fx.witness, fx.unrequested, DIRECT_KEY, DIRECT_HEADER))
        assert fx.note.read_text(encoding='utf-8') == fx.original
        diagnostic = (mode, name, gap, deny, run.returncode, fx.trace, shown[-600:])
        discovery = [('GET', DISCOVERY)]
        if needs_sdk:
            assert run.returncode == 1 and not run.stdout and not fx.trace and not hits, diagnostic
            if listing:
                assert 'model discovery failed' in run.stderr, diagnostic
            else:
                assert json.loads(run.stderr) == SDK_ERROR, diagnostic
            result = 'SDK required before HTTP or file read'
        elif gap == 'catalog refresh':
            assert run.returncode == 1 and not run.stdout and not fx.trace and not hits, diagnostic
            assert '--refresh is only supported for ChatGPT model listings' in run.stderr, diagnostic
            result = 'refresh not supported; no HTTP'
        elif mode == 'current' and deny == 'spaced':
            assert run.returncode != 0 and not run.stdout and not hits and not fx.trace, diagnostic
            assert 'invalid provider model identifier' in run.stderr, diagnostic
            result = 'non-ID spelling rejected without losing the original selector'
        elif deny:
            assert run.returncode != 0 and not run.stdout and not hits, diagnostic
            assert ('not allowed' if mode == 'go' else 'allowed_models') in run.stderr, diagnostic
            assert fx.trace == (discovery if mode == 'go' or deny != 'local' else []), diagnostic
            result = 'model rejected by scoped allowlist without inference or file read'
        elif listing:
            assert run.returncode == 0 and not hits, diagnostic
            assert fx.trace == discovery + [('GET', fx.mount + 'models')], diagnostic
            assert [row['id'] for row in json.loads(run.stdout)] == [model], diagnostic
            result = 'selected mounted catalog; only admitted paid ID'
        else:
            assert run.returncode == 0, diagnostic
            if mode != 'go':
                assert run.stdout.strip() == ''.join(fx.parts), diagnostic
            expected = discovery + [fx.post] * 2
            if mode != 'go' and name == FAMILY:
                expected = (discovery + [fx.post]) * 2  # Existing canonical tool loop re-discovers.
            assert fx.trace == expected and len(fx.bodies) == 2, diagnostic
            assert hits and all(mask == 0x20 for mask in hits), 'missing real file read'
            result = f'2 scoped POSTs /chat/completions; model={model}; paired read and streamed answer'
            if effort:
                result += f'; effort={effort}'
            if mode == 'go':
                result += ' (one-session PTY consent)'
        kind = 'tagged' if tagged else 'untagged'
        label = gap or deny or ('catalog' if listing else selector)
        print(f'OK {mode} {name} {kind} {label}: {result}', flush=True)


def launch_boundaries(binary):
    # Both target models are allowed locally. Rejecting a switch cannot rely
    # on an unrelated profile denial or a missing proxy selection.
    with egress_sink() as (sink, blocked), ZenJourney(
            binary, 'current', 'zen-lab', MAIN, MAIN, True, sink) as fx:
        yaml = fx.config.read_text(encoding='utf-8')
        fx.config.write_text(yaml.replace(json.dumps([MAIN]), json.dumps([MAIN, NEIGHBOR])), encoding='utf-8')
        argv = [str(fx.cli), 'chat', '--no-session', '--skills', 'none', '--tools', 'none',
                '-p', f'zen-lab:{MAIN}']
        with Chat(argv, dict(fx.env, TERM='xterm-256color'), fx.workspace) as tty:
            tty.expect('Type a message', idle_model=MAIN, timeout=5)
            for name, message in (('zen-lab', 'launch-only provider route'),
                                  ('zen-other', 'provider has no supported native switch route')):
                tty.send(f'/model {name}:{NEIGHBOR}')
                tty.expect(message, timeout=5)
                tty.send('/model')
                tty.expect(f'Current model: zen-lab:{MAIN}', timeout=5)
            tty.quit()
        assert not fx.trace and not blocked
        fx.only_cli()
        print('OK current same-alias and cross-alias live rebinding refused before HTTP')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path, metavar='ABS_BINARY')
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('ABS_BINARY must be an existing absolute executable path')
    binary, mode = args.binary, args.mode
    for name, model, tagged in ((FAMILY, MAIN, False), ('zen-lab', MAIN, False),
                                ('zen-lab', MAIN, True), ('zen-other', NEIGHBOR, True)):
        drive(binary, mode, name, model, model, tagged=tagged)
    drive(binary, mode, 'zen-lab', 'BIG_PICKLE', 'big-pickle', tagged=True)
    drive(binary, mode, 'zen-lab', MAIN + '-high', MAIN, tagged=True, effort='high')
    drive(binary, mode, 'zen-other', NEIGHBOR, NEIGHBOR, tagged=True, listing=True)
    if mode in ('go', 'current'):
        drive(binary, mode, 'zen-other', MAIN, NEIGHBOR, tagged=True, deny='local')
        drive(binary, mode, 'zen-lab', 'Big Pickle', 'big-pickle', deny='spaced')
    if mode == 'current':
        # Strict temporary gaps are asserted only in this wave's candidate mode.
        drive(binary, mode, 'zen-lab', MAIN + '-high', MAIN, effort='high', deny='wire')
        drive(binary, mode, 'zen-lab', MAIN + '-high', MAIN, effort='high', deny='selector')
        drive(binary, mode, 'zen-lab', 'BIG_PICKLE', 'big-pickle', deny='wire')
        launch_boundaries(binary)
        drive(binary, mode, 'zen-lab', 'fast', MAIN, gap='fast')
        drive(binary, mode, 'zen-lab', MAIN, MAIN, gap='mapped model')
        drive(binary, mode, 'zen-lab', MAIN, MAIN, gap='canonical grant only')
        drive(binary, mode, 'zen-lab', MAIN, MAIN, listing=True, gap='catalog refresh')
        for name in ('mistral', 'openai-compatible', 'openai-decisions'):
            drive(binary, mode, name, MAIN, MAIN, gap='reserved name')


if __name__ == '__main__':
    main()
