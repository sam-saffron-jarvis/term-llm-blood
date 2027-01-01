#!/usr/bin/env python3
"""Exercise scoped Grok effort selectors and a local read in the standalone CLI."""

import json
from pathlib import Path
import sys
from uuid import UUID

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from test_grok_journey import (ARGS, DISCOVERY, MODEL, SYSTEM, FixtureHandler, GrokJourney,
                              answer_events, egress_sink, read_events)


class EffortJourney(GrokJourney):
    # GrokJourney inherits the web agent fixture's short private /tmp tree and copies only the CLI.
    limit = 3072

    def configure(self, binary, sink, *, effort, requested, tool):
        super().configure(binary, sink, tool=tool)
        self.effort = effort
        self.requested = requested
        self.selector = MODEL + '-' + effort
        self.allowed = [MODEL, self.selector]
        config = self.config.read_text(encoding='utf-8')
        self.config.write_text(config.replace(f'allowed_models: [{MODEL}]',
                                              f'allowed_models: {json.dumps(self.allowed)}'),
                               encoding='utf-8')

    def argv(self):
        args = super().argv()
        args[args.index('--max-output-tokens') + 1] = str(self.requested)
        args[args.index('-p') + 1] = 'grok:' + self.selector
        return args

    def validate_post(self, headers, body, index):
        assert headers.get('X-Grok-Model-Override') == body['model'] == MODEL
        assert headers.get_content_type() == 'application/json'
        assert 'text/event-stream' in headers.get('Accept', '')
        assert body['reasoning'] == {'effort': self.effort, 'summary': 'auto'}
        assert body['max_output_tokens'] == min(self.requested, self.limit)
        assert body['stream'] is True and body['store'] is False
        assert SYSTEM in body['instructions']
        assert 'reasoning.encrypted_content' in body['include']
        assert {'messages', 'previous_response_id'}.isdisjoint(body)
        session = body['prompt_cache_key']
        assert session and headers.get('X-Grok-Session-Id') == headers.get('X-Grok-Conv-Id') == session
        request_id = UUID(headers['X-Grok-Req-Id'])
        assert request_id.version == 4 and request_id not in self.request_ids
        self.request_ids.add(request_id)
        assert [row['content'] for row in body['input'] if row.get('role') == 'user'] == [self.prompt]
        raw = json.dumps(body, ensure_ascii=False)
        assert self.inactive_line not in raw and self.token not in raw
        tools = body.get('tools') or []
        if self.tool:
            assert sorted(t['name'] for t in tools) == ['manage_workspace', 'read_file']
            tool, = [t for t in tools if t['name'] == 'read_file']
            assert tool['type'] == 'function' and tool['name'] == 'read_file'
            assert body['tool_choice'] == 'auto'
        else:
            assert not tools
        if index:
            assert self.tool and index == 1
            assert self.bodies[0]['prompt_cache_key'] == session
            self.receipt(body)
        else:
            assert self.witness not in raw, 'file content appeared before the authorized read'

    def _handler(self):
        fx = self

        class Peer(FixtureHandler):
            def route(self):
                step = (self.command, self.path)
                fx.trace.append(step)
                try:
                    assert self.headers.get_all('Authorization') == ['Bearer ' + fx.token]
                    assert not any(name in self.headers for name in ('Cookie', 'Proxy-Authorization', 'X-Api-Key', 'X-Userid'))
                    if step == ('GET', DISCOVERY):
                        self.doc(200, {'revision': 1, 'providers': [{
                            'id': 'grok', 'family': 'inference', 'config': {'model': MODEL, 'allowed_models': fx.allowed},
                            'routes': [{'name': 'grok', 'profile': 'grok', 'local_prefix': fx.mount,
                                        'websocket': False}],
                        }]})
                    elif step == ('GET', fx.mount + 'models'):
                        self.doc(200, {'data': [{
                            'id': MODEL, 'api_backend': 'responses', 'max_completion_tokens': fx.limit,
                            'reasoning_efforts': [{'value': 'low'}, {'value': 'high'}],
                        }]})
                    else:
                        assert step == ('POST', fx.mount + 'responses'), 'not the authorized Responses route'
                        size = int(self.headers['Content-Length'])
                        assert 0 < size <= 1024 * 1024
                        body = json.loads(self.rfile.read(size))
                        index = len(fx.bodies)
                        fx.validate_post(self.headers, body, index)
                        fx.bodies.append(body)
                        rows = read_events(fx.call_id) if fx.tool and not index else answer_events(fx.parts)
                        chunks = [f'event: {row["type"]}\r\ndata: {json.dumps(row, ensure_ascii=False)}\r\n\r\n'.encode()
                                  for row in rows]
                        self.reply(200, 'text/event-stream', [*chunks, b'data: [DONE]\r\n\r\n'])
                except (AssertionError, KeyError, TypeError, ValueError) as exc:
                    fx._record_error(f'{self.command} {self.path}: {exc}')
                    self.deny()

            do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = route

        return Peer


def journey(binary, *, effort, requested, tool):
    with egress_sink() as (sink, blocked), EffortJourney() as fx:
        fx.configure(binary, sink, effort=effort, requested=requested, tool=tool)
        note = fx.workspace / ARGS['path']
        original = f'{fx.inactive_line}\n{fx.witness}\n'
        note.write_text(original, encoding='utf-8')
        with watch_effect(note, opens=True) as drain:
            result = fx.ask()
            hits = drain()
        fx.assert_clean()
        assert not blocked, ('unexpected egress or public catalog access', blocked)
        count = 2 if tool else 1
        expected = [('GET', DISCOVERY), ('GET', fx.mount + 'models')]
        expected += [('POST', fx.mount + 'responses')] * count
        assert fx.trace == expected, (fx.trace, result.returncode, result.stderr)
        assert len(fx.bodies) == count
        assert result.returncode == 0 and result.stdout.strip() == ''.join(fx.parts), result
        assert not any(value in result.stdout + result.stderr for value in
                       (fx.token, fx.witness, fx.inactive_line, 'opaque_' + fx.call_id))
        if tool:
            assert hits and all(mask == 0x20 for mask in hits), 'expected a genuine file open and no write'
        else:
            assert not hits, 'tool-free request opened or modified the workspace file'
        assert note.read_text(encoding='utf-8') == original
        fx.only_cli()


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1])
    journey(binary, effort='high', requested=100000, tool=True)
    journey(binary, effort='low', requested=1536, tool=False)
    print('PASS: standalone scoped Grok high/low, catalog cap, and authorized read continuation (loopback only)')
