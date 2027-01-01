#!/usr/bin/env python3
"""Offline scoped Grok differential: grok_effort_parity.py ABS_BINARY go|previous|current.

Use the same synthetic requests and streaming peers for each CLI. Every run
copies only that executable and isolates HOME/XDG. Go is a comparator, not a
runtime dependency; a loopback result does not certify any live service.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

sys.dont_write_bytecode = True
from grok_parity import ANSWER, DISCOVERY, MODEL, SDK_ERROR, TOKEN, ask, check_sdk, scoped_proxy, success
from test_grok_effort_shared import Shared
from recovery_fixture import watch_effect
from test_model_switch_guardian import Chat
from test_grok_journey import (ARGS, SYSTEM, FixtureHandler, GrokJourney, answer_events,
                              egress_sink, read_events)


HIGH = MODEL + '-high'
LOW = MODEL + '-low'
MODELS = [MODEL, HIGH, LOW]
LITERAL_BASE = 'grok-fixture-77'
LITERAL = LITERAL_BASE + '-high'
LOCAL_CAP = 8192
LITERAL_CAP = 4096


def check_reasoning(body, effort):
    keys = {'reasoning', 'reasoning_effort', 'thinking', 'output_config'}
    assert {key: body[key] for key in keys & body.keys()} == (
        {'reasoning': {'effort': effort, 'summary': 'auto'}} if effort else {}
    ), body


def basic(binary, mode):
    with scoped_proxy([MODEL]) as (url, mount, trace):
        success(ask(binary, url, MODEL, [MODEL]), trace, url, mount)
    for effort, selector in (('low', LOW), ('high', HIGH)):
        allowed = [MODEL, selector]
        with scoped_proxy(allowed) as (url, mount, trace):
            result = ask(binary, url, selector, allowed)
            if mode == 'previous':
                check_sdk(result, trace)
                continue
            assert result.returncode == 0 and result.stdout.strip() == ANSWER, (result, trace)
            assert [(method, path) for method, path, _, _ in trace] == [
                ('GET', DISCOVERY), ('GET', mount + '/models'), ('POST', mount + '/responses'),
            ], trace
            assert trace[1][2].get('authorization') == 'Bearer ' + TOKEN and trace[1][3] is None
            check_reasoning(trace[-1][3], effort)
            assert 'max_output_tokens' not in trace[-1][3]
            # Reuse the Grok parity script's exact header/body/SSE checks for the common fields.
            method, path, headers, body = trace[-1]
            common = {key: val for key, val in body.items() if key != 'reasoning'}
            success(result, [trace[0], (method, path, headers, common)], url, mount)


class CatalogJourney(GrokJourney):
    def __init__(self, selector, *, advertise_literal=False, deny=False, legacy=False):
        self.selector = selector
        self.advertise_literal = advertise_literal
        self.base_model, self.effort = selector.rsplit('-', 1)
        literal = advertise_literal and self.base_model == LITERAL_BASE
        self.deny_base = deny
        self.legacy = legacy
        self.wire_model = selector if literal else self.base_model
        if literal:
            self.effort = ''
        self.cap = LITERAL_CAP if literal else LOCAL_CAP
        super().__init__()

    def configure(self, source, sink, *, tool):
        super().configure(source, sink, tool=tool)
        self.env['NO_PROXY'] = self.env['no_proxy'] = '127.0.0.1'
        allowed = [self.selector] if self.deny_base else [self.base_model, self.selector]
        default = self.selector if self.deny_base else self.base_model
        self.config.write_text(f'''default_provider: grok
provider_discovery: config
providers:
  grok:
    model: {default}
    allowed_models: {json.dumps(allowed)}
proxy:
  url: {self.provider_url}
  token: {self.token}
  providers: [grok]
skills:
  enabled: false
''', encoding='utf-8')

    def argv(self):
        argv = super().argv()
        argv[argv.index('-p') + 1] = 'grok:' + self.selector
        return argv

    def catalog(self):
        base = {'id': self.base_model, 'api_backend': 'responses', 'max_completion_tokens': LOCAL_CAP,
                'reasoning_efforts': [{'value': ' Low '}, {'value': 'HIGH'}]}
        if self.legacy:
            # Empty data falls through to models; nonempty model beats id.
            return {'data': [], 'models': [{**base, 'id': 'unused-id', 'model': self.base_model,
                                           'api_backend': 'Responses'}]}
        records = [base]
        if self.advertise_literal:
            records.append({'id': self.selector, 'api_backend': 'responses',
                            'max_completion_tokens': LITERAL_CAP})
        return {'data': records}

    def validate_post(self, headers, body, index):
        assert headers.get('X-Grok-Model-Override') == body['model'] == self.wire_model
        assert headers.get_content_type() == 'application/json'
        assert headers.get('Accept') == 'text/event-stream'
        check_reasoning(body, self.effort)
        assert body['max_output_tokens'] == self.cap, body
        assert body['stream'] is True and body['store'] is False
        assert body['include'] == ['reasoning.encrypted_content'] and body['text'] == {'verbosity': 'low'}
        assert {'messages', 'previous_response_id'}.isdisjoint(body)
        assert [row['content'] for row in body['input'] if row.get('role') == 'user'] == [self.prompt]
        assert SYSTEM in body['instructions']
        session = body['prompt_cache_key']
        assert session and headers.get('X-Grok-Session-Id') == headers.get('X-Grok-Conv-Id') == session
        rid = UUID(headers['X-Grok-Req-Id'])
        assert rid.version == 4 and rid not in self.request_ids
        self.request_ids.add(rid)
        raw = json.dumps(body, ensure_ascii=False)
        assert self.token not in raw and self.inactive_line not in raw
        tools = body.get('tools') or []
        assert sorted(t['name'] for t in tools) == (self.expected_tools if self.tool else [])
        if index:
            assert self.tool and index == 1 and self.bodies[0]['prompt_cache_key'] == session
            self.receipt(body)
        else:
            assert self.witness not in raw

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                call = self.command, self.path
                fx.trace.append(call)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token], 'proxy auth'
                    assert not any(key in self.headers for key in ('Cookie', 'X-Api-Key', 'Proxy-Authorization'))
                    if call == ('GET', DISCOVERY):
                        self.doc(200, {'revision': 1, 'providers': [{
                            'id': 'grok', 'family': 'inference',
                            'config': {'allowed_models': [fx.base_model, fx.selector]},
                            'routes': [{'name': 'grok', 'profile': 'grok', 'local_prefix': fx.mount,
                                        'websocket': False}],
                        }]})
                    elif call == ('GET', fx.mount + 'models'):
                        self.doc(200, fx.catalog())
                    else:
                        assert call == ('POST', fx.mount + 'responses'), 'wrong inference route'
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 1024 * 1024
                        body = json.loads(self.rfile.read(size))
                        index = len(fx.bodies)
                        fx.validate_post(self.headers, body, index)
                        fx.bodies.append(body)
                        if fx.deny_base:
                            # For Go, a policy discrepancy is only observed;
                            # this case never returns successful inference.
                            self.doc(403, {'error': 'fixture denies this base'})
                            return
                        rows = read_events(fx.call_id) if fx.tool and not index else answer_events(fx.parts)
                        chunks = [f'event: {row["type"]}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n'.encode()
                                  for row in rows]
                        self.reply(200, 'text/event-stream', [*chunks, b'data: [DONE]\n\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{call}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Peer


def go_read(fx):
    # Go needs a disposable one-session workspace grant for the very same read.
    fw = fx.workspace
    with Chat(fx.argv(), dict(fx.env, TERM='xterm-256color'), fw) as tty:
        tty.expect('Allow workspace access?', timeout=5)
        tty.expect('Allow this session', timeout=5)
        assert str(fw).encode() in tty.output and len(fx.bodies) == 1
        assert os.write(tty.fd, b'2') == 1
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            tty.read(min(deadline, time.monotonic() + 0.05))
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.status = status
                assert os.waitstatus_to_exitcode(status) == 0, tty.output
                break
        assert tty.status is not None and fx.parts[-1].encode() in tty.output, tty.output
        return tty.output.decode(errors='replace')


def catalog_journey(binary, mode, selector, *, tool=False, advertise_literal=False, legacy=False):
    with egress_sink() as (sink, blocked), CatalogJourney(
        selector, advertise_literal=advertise_literal, legacy=legacy,
    ) as fx:
        fx.expected_tools = ['manage_workspace', 'read_file'] if mode == 'go' and tool else ['read_file']
        fx.configure(binary, sink, tool=tool)
        note = fx.workspace / ARGS['path']
        original = f'{fx.inactive_line}\n{fx.witness}\n'
        note.write_text(original, encoding='utf-8')
        with watch_effect(note, opens=True) as drain:
            if mode == 'go' and tool:
                shown = go_read(fx)
            else:
                run = fx.ask()
                shown = run.stdout + run.stderr
                if mode == 'previous':
                    check_sdk(run, fx.trace)
                else:
                    assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), (run, fx.trace, fx._errors)
            hits = drain()
        fx.assert_clean()
        assert not blocked, blocked
        assert not any(value in shown for value in (fx.token, fx.witness, fx.inactive_line, 'opaque_' + fx.call_id))
        assert note.read_text(encoding='utf-8') == original
        if mode == 'previous':
            assert not hits and not fx.bodies
        else:
            assert bool(hits) == tool and all(mask == 0x20 for mask in hits), hits
            assert fx.trace == [('GET', DISCOVERY), ('GET', fx.mount + 'models'),
                                *[('POST', fx.mount + 'responses')] * (2 if tool else 1)], fx.trace
        fx.only_cli()


class DefaultJourney(CatalogJourney):
    # A list of scalar model names supplies neither aliases nor grants.
    def configure(self, source, sink, *, tool):
        super().configure(source, sink, tool=tool)
        config = self.config.read_text(encoding='utf-8')
        self.config.write_text(config.replace(f'model: {MODEL}',
                               f'model: {HIGH}\n    models: [{MODEL}, {HIGH}]'), encoding='utf-8')

    def argv(self):
        args = super().argv()
        i = args.index('-p')
        if self.effort:
            del args[i:i+2]
        else:
            args[i+1] = 'grok:' + MODEL
        return args

    def catalog(self):
        return {'data': [{'id': MODEL, 'api_backend': 'responses', 'max_completion_tokens': 78000}]}


def configured_selection(binary, mode):
    for effort, cap in [('high', 78000), ('', 64000)]:
        with egress_sink() as (sink, blocked), DefaultJourney(HIGH) as fx:
            fx.effort, fx.cap = effort, cap
            fx.configure(binary, sink, tool=False)
            run = fx.ask()
            assert not blocked
            fx.assert_clean()
            if mode == 'previous':
                check_sdk(run, fx.trace)
                continue
            assert run.returncode == 0 and run.stdout.strip() == ''.join(fx.parts), run
            steps = [('GET', DISCOVERY)]
            if effort:
                steps.append(('GET', fx.mount + 'models'))
            assert fx.trace == steps + [('POST', fx.mount + 'responses')], fx.trace


def advertised_ids(binary):
    # Listing a literal ID is distinct from choosing its inference settings.
    with egress_sink() as (sink, blocked), CatalogJourney(HIGH, advertise_literal=True) as fx:
        fx.configure(binary, sink, tool=False)
        run = subprocess.run([fx.binary, 'models', '-p', 'grok', '--json'], env=fx.env, cwd=fx.workspace,
                             stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=6)
        assert not blocked and run.returncode == 0, run
        assert [row['id'] for row in json.loads(run.stdout)] == [MODEL, HIGH]
        assert fx.trace == [('GET', DISCOVERY), ('GET', fx.mount + 'models')]
        fx.only_cli()


def denial_controls(binary, mode):
    excluded = 'grok-unallowed-fixture-high'
    with scoped_proxy(MODELS) as (url, _, trace):
        run = ask(binary, url, excluded, MODELS)
        assert run.returncode != 0 and not run.stdout and 'allowed_models' in run.stderr, run
        assert all((method, path) == ('GET', DISCOVERY) for method, path, _, _ in trace), trace
    with egress_sink() as (sink, blocked), CatalogJourney(HIGH, deny=True) as fx:
        fx.configure(binary, sink, tool=False)
        run = fx.ask()
        assert run.returncode != 0 and not run.stdout, (run, fx.trace, fx._errors)
        assert not blocked, blocked
        if mode == 'previous':
            check_sdk(run, fx.trace)
        else:
            expected = [('GET', DISCOVERY), ('GET', fx.mount + 'models')]
            if mode == 'go':
                expected.append(('POST', fx.mount + 'responses'))
                assert '403' in run.stderr, run
            else:
                assert 'not allowed' in run.stderr, run
            assert fx.trace == expected, (run, fx.trace)


def candidate_gaps(binary):
    # Assertions about this release only. These are not permanent contracts.
    for selection in ('providers: []', 'direct: [grok]', 'providers: [grok]\n  tag: fixture'):
        with scoped_proxy([MODEL, HIGH]) as (url, _, trace):
            run = ask(binary, url, HIGH, [MODEL, HIGH], proxy_selection=selection,
                      options=f'    base_url: {url}/direct-trap\n')
            check_sdk(run, trace)
    for option in ('reasoning: high', 'models: [{id: grok-4.6, alias: mapped}]'):
        with scoped_proxy([MODEL, HIGH]) as (url, _, trace):
            check_sdk(ask(binary, url, HIGH, [MODEL, HIGH], options=f'    {option}\n'), trace)

    with Shared(binary) as fx:
        config = fx.config.read_text(encoding='utf-8').replace('type: openai_compatible', 'type: grok')
        fx.config.write_text(config.replace('providers: [grok]', 'providers: [nearby]'), encoding='utf-8')
        check_sdk(fx.run('ask', '--text', '--no-session', '--no-search', '--tools', 'none',
                         '-p', 'nearby:' + HIGH, 'Do not infer using the canonical binding.'), fx.trace)

    # A same-key CLI change cannot reuse the native launch binding. A
    # cross-provider change cannot create a new Grok launch in this session.
    with Shared(binary) as fx:
        args = [str(fx.binary), 'chat', '--no-session', '--skills', 'none', '--tools', 'none', '-p', 'grok:' + HIGH]
        with Chat(args, fx.env, fx.workspace) as tty:
            tty.expect('Type a message', idle_model=HIGH, timeout=5)
            tty.send('/model grok:' + LOW)
            tty.expect('Model: grok:' + LOW, timeout=5)
            tty.send('This selector was not bound at startup.')
            tty.expect(SDK_ERROR['message'], timeout=5)
            tty.send('/model nearby:' + HIGH)
            tty.expect('Switched model to nearby:' + HIGH, timeout=5)
            tty.send('/model grok:' + HIGH)
            tty.expect('provider has no supported native switch route', timeout=5)
            tty.quit()
        fx.idle()


def drive(binary, mode):
    basic(binary, mode)
    advertised_ids(binary)
    catalog_journey(binary, mode, LOW, legacy=True)
    catalog_journey(binary, mode, HIGH, tool=True)
    # Same selector with and without the literal record; Grok 4.6 is
    # different because Go can pre-split its statically known effort.
    catalog_journey(binary, mode, LITERAL)
    catalog_journey(binary, mode, LITERAL, advertise_literal=True)
    catalog_journey(binary, mode, HIGH, advertise_literal=True)
    configured_selection(binary, mode)
    denial_controls(binary, mode)
    if mode == 'current':
        candidate_gaps(binary)
    print(f'OK {mode}: plain Grok retains discovery + Responses (no catalog)')
    if mode == 'previous':
        print('OK previous: low/high and literal selectors require the SDK before any HTTP')
    else:
        print(f'OK {mode}: configured high uses 78000 catalog cap; plain override skips catalog and caps at 64000')
        print(f'OK {mode}: low/high use scoped catalog then resolved model, exact reasoning and 8192 cap; '
              'high replays one authorized read and opaque reasoning')
        print(f'OK {mode}: catalog-only effort splits; competing exact literal wins with its own 4096 cap; '
              'the statically known Grok 4.6 effort still pre-splits')
    if mode == 'go':
        print('OK go: disallowed selector stops; selector-only allowlist reaches peer, which rejects base (403)')
    elif mode == 'current':
        print('OK current: disallowed selector/base stop before inference; unsupported options stay on SDK path')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('mode', choices=('go', 'previous', 'current'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('enable Python assertions')
    if not args.binary.is_absolute() or not args.binary.is_file() or not os.access(args.binary, os.X_OK):
        parser.error('binary must be an absolute path to an existing executable')
    drive(args.binary, args.mode)
