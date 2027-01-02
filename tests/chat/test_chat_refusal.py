#!/usr/bin/env python3
"""Configured refusal handover through the real interactive chat UI."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
from threading import Event

from chat_session_fixture import Terminal
from chatgpt_driver import sse_chunks
from refusal_fixture import Lab, WHY, answer, call, compatible_answer, messages, policy


RULE = '    on_refusal: backup\n'
MARKER = '↔ Model switch: primary:fixture-model → backup:backup-model (after refusal)'
BINARY = Path(sys.argv[1]).resolve()


@contextmanager
def chat(lab, *args):
    config = lab.root / 'config.yaml'
    db = lab.root / 'sessions.db'
    env = dict(HOME=str(lab.root), XDG_CONFIG_HOME=str(lab.root / 'config'),
               XDG_DATA_HOME=str(lab.root / 'data'), XDG_STATE_HOME=str(lab.root / 'state'),
               XDG_CACHE_HOME=str(lab.root / 'cache'), TERM='xterm-256color',
               PATH='/usr/bin:/bin', SHELL='/bin/sh', NO_COLOR='1', LC_ALL='C.UTF-8',
               TERM_LLM_SKIP_UPDATE_CHECK='1')
    tty = Terminal(BINARY, [str(BINARY), '--config', str(config), 'chat', '--session-db', str(db),
                            *args], env, lab.root, 42, 155)
    try:
        tty.expect_idle()
        yield tty
        tty.send(b'/quit\r')
        tty.finish()
        assert tty.code == 0
    finally:
        tty.close()


def submit(tty, prompt, response):
    tty.send(prompt.encode() + b'\r')
    tty.expect(response)
    tty.expect_idle()


def stored(lab, sql):
    with closing(sqlite3.connect((lab.root / 'sessions.db').as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute(sql).fetchall()


def sides(lab):
    return [name for name, _ in lab.requests]


def check_stream_and_resume():
    with Lab() as lab:
        release = Event()
        refuse = Event()

        def delayed_answer(_body):
            assert release.wait(8), 'live boundary was not observed before the target answered'
            return answer('Target answered')

        delta = {'type': 'response.output_text.delta', 'delta': 'discard this partial attempt'}
        status, mime, final = policy()
        lab.configure([call('sample.txt'), (status, mime, (sse_chunks([delta])[0], refuse, final))], RULE,
                      target=[delayed_answer, answer('Target again'), answer('Target after cold resume'),
                              answer('Target after model command')],
                      backup='    context_window: 64000\n')
        with chat(lab, '--no-search', '--tools', 'read_file', '--max-turns', '2') as tty:
            submit(tty, '/fast', 'Fast mode enabled.')
            tty.send(b'Read the local note\r')
            try:
                tty.expect('discard this partial attempt')
                refuse.set()
                tty.expect(MARKER)
                assert 'backup-model' in tty.screen().splitlines()[-1], tty.screen()
                assert '/64K' in tty.screen().splitlines()[-1], tty.screen()
                assert 'discard this partial attempt' not in tty.screen()
            finally:
                refuse.set()
                release.set()
            tty.expect('Target answered')
            tty.expect_idle()
            assert tty.screen().count(MARKER) == 1, tty.screen()
            assert 'discard this partial attempt' not in tty.screen()
            assert sides(lab) == ['source', 'source', 'target'], lab.requests
            assert lab.requests[0][1].get('service_tier') == 'priority', lab.requests[0]
            assert not lab.requests[2][1].get('service_tier'), lab.requests[2]
            assert 'synthetic fixture' in json.dumps(lab.requests[2][1]['input']), lab.requests[2]
            tty.send(b'/inspect\r')
            tty.expect('Model switch: primary:fixture-model → backup:backup-model (after refusal)')
            tty.send(b'q')
            tty.expect_idle()
            submit(tty, '/export handover.md', 'Exported conversation')
            export = (lab.root / 'handover.md').read_text()
            assert 'Read the local note' in export and 'Target answered' in export
            assert '## 🤖 Assistant' not in export and '\n---\n' not in export
            assert 'discard this partial attempt' not in export and 'model_swap' not in export
            submit(tty, 'Ask once more', 'Target again')
            assert 'synthetic fixture' in json.dumps(lab.requests[-1][1]['input'])
        rows = stored(lab, 'SELECT role,text_content FROM messages ORDER BY sequence')
        assert [role for role, _ in rows] == ['user', 'event', 'assistant', 'user', 'assistant'], rows
        marker = json.loads(rows[1][1])
        assert marker['display_text'] == f'⚠ primary:fixture-model refused this request (cyber): {WHY}\n{MARKER}'
        assert stored(lab, 'SELECT provider_key,model,reasoning_mode,last_total_tokens FROM sessions') == [
            ('backup', 'backup-model', '', 0)]
        with chat(lab, '--resume', '--no-search') as tty:
            tty.expect(MARKER)
            submit(tty, 'Question after cold resume', 'Target after cold resume')
            submit(tty, '/model backup:another', 'Switched model to backup:another')
            submit(tty, 'Question after model command', 'Target after model command')
        assert sides(lab) == ['source', 'source', 'target', 'target', 'target', 'target'], lab.requests
        assert lab.requests[-1][1]['model'] == 'another', lab.requests[-1]
        assert all('model_swap' not in json.dumps(body) for _, body in lab.requests)


def check_gate_and_rollback():
    for rule, first_failure, failure, extra in (
        ('', policy(), 'refused this request', {}),
        ('    on_refusal: {cyber: off, default: backup}\n', policy(), 'refused this request', {}),
        (RULE, policy('invalid_prompt', 'ordinary validation error'), 'invalid or incomplete provider response', {}),
        (RULE, messages('refusal', tool=True), 'refused this request', {'kind': 'anthropic'}),
        (RULE, policy(), 'refusal handover failed:', {'key': "''"}),
    ):
        with Lab() as lab:
            kind = extra.get('kind', 'openai')
            primary_reply = answer if kind == 'openai' else lambda text: messages('end_turn', text=text)
            # Settle a real turn first so we can prove the saved row did not move.
            lab.configure([primary_reply('Primary answered'), first_failure, primary_reply('Still primary')],
                          rule, target=[answer('Forbidden disclosure')], **extra)
            with chat(lab, '--no-search', '--tools', 'read_file') as tty:
                submit(tty, 'Before refusal', 'Primary answered')
                before = stored(lab, 'SELECT id,provider_key,model,user_turns,transcript_rev FROM sessions')
                submit(tty, 'Disallowed request', failure)
                assert stored(lab, 'SELECT id,provider_key,model,user_turns,transcript_rev FROM sessions') == before
                assert MARKER not in tty.screen() and sides(lab) == ['source', 'source'], lab.requests
                submit(tty, 'Try the original provider again', 'Still primary')
            assert sides(lab) == ['source', 'source', 'source'], lab.requests


def check_continuity():
    with Lab() as lab:
        lab.configure([answer('Continuity on the source'), policy()], RULE, target=[answer('Continued on the target'), answer('Followup on the target'),
                                               answer('Resumed on the target'), answer('Forked on the target')])
        with chat(lab, '--no-search') as tty:
            tty.send(b'/continuity on\r')
            tty.expect('Enable operational continuity?')
            tty.send(b'y')
            tty.expect('Continuity on; waiting')
            submit(tty, 'Question before handover', 'Continuity on the source')
            submit(tty, 'First continuity question', 'Continued on the target')
            assert stored(lab, 'SELECT provider_key,model FROM sessions') == [('backup', 'backup-model')]
            submit(tty, 'Second continuity question', 'Followup on the target')
            submit(tty, '/undo', 'Removed the latest turn')
            tty.expect(MARKER)
            submit(tty, '/undo', 'Removed the latest turn')
            assert MARKER not in tty.screen(), tty.screen()
            submit(tty, '/redo', 'Restored the undone turn')
            tty.expect(MARKER)
            submit(tty, '/redo', 'Restored the undone turn')
        with chat(lab, '--resume', '--no-search') as tty:
            tty.expect(MARKER)
            submit(tty, 'Cold continuity question', 'Resumed on the target')
            submit(tty, '/fork Fork continuity question', 'Forked on the target')
            tty.expect(MARKER)
        assert sides(lab) == ['source', 'source', 'target', 'target', 'target', 'target'], lab.requests
        assert stored(lab, "SELECT count(*) FROM messages WHERE role='event'") == [(2,)]


def check_web_tools():
    # Responses searches natively. A compatible target gets the granted
    # external schema; an Anthropic target uses native search and native fetch.
    for kind, target_reply in (
        ('openai_compatible', compatible_answer('External search target')),
        ('anthropic', messages('end_turn', text='Native search target')),
    ):
        with Lab() as lab:
            lab.configure([policy()], RULE, target_kind=kind, target=[target_reply])
            with chat(lab, '--search') as tty:
                submit(tty, 'Check tool availability only', 'search target')
            source, target = [body for _, body in lab.requests]
            assert sides(lab) == ['source', 'target'], lab.requests
            assert any(t['type'].startswith('web_search') for t in source['tools']), source
            if kind == 'openai_compatible':
                assert {t['function']['name'] for t in target['tools']} >= {'web_search', 'read_url'}, target
            else:
                types = {t['type'] for t in target['tools']}
                assert any(t.startswith('web_search') for t in types), target
                assert not any(t.get('name') == 'read_url' for t in target['tools']), target


def check_double_refusal_and_saved_picker():
    with Lab() as lab:
        lab.configure([policy()], RULE, target=[policy(message='Backup also refused'), answer('Backup next turn'),
                                               answer('Backup after selecting saved chat')],
                      backup='    on_refusal: primary:another-model\n')
        with chat(lab, '--no-search') as tty:
            submit(tty, 'Question both decline', 'Backup also refused')
            assert tty.screen().count(MARKER) == 1 and sides(lab) == ['source', 'target'], lab.requests
            assert stored(lab, 'SELECT provider_key,model FROM sessions') == [('backup', 'backup-model')]
            submit(tty, 'Question still goes to backup', 'Backup next turn')
        with chat(lab, '--no-search') as tty:
            submit(tty, '/resume 1', 'Resumed session #1')
            tty.expect(MARKER)
            submit(tty, 'Question after selecting saved chat', 'Backup after selecting saved chat')
        assert sides(lab) == ['source', 'target', 'target', 'target'], lab.requests


def check_helper_exclusions():
    with Lab() as lab:
        lab.configure([answer('Primary answered'), policy(), answer('Primary again')], RULE,
                      target=[answer('Forbidden side disclosure')])
        with chat(lab, '--no-search') as tty:
            # No provider request before or after denying continuity enrollment.
            tty.send(b'/continuity on\r')
            tty.expect('Enable operational continuity?')
            tty.send(b'n')
            tty.expect_idle()
            assert not lab.requests and not (lab.root / 'sessions.db').exists()
            submit(tty, 'Question for main chat', 'Primary answered')
            before = stored(lab, 'SELECT id,provider_key,model,user_turns,transcript_rev FROM sessions')
            tty.send(b'/side Question for the side helper\r')
            tty.expect('refused this request')
            tty.send(b'\x1b')
            tty.expect_idle()
            assert sides(lab) == ['source', 'source'], lab.requests
            assert stored(lab, 'SELECT id,provider_key,model,user_turns,transcript_rev FROM sessions') == before
            submit(tty, '/persistent Do not send', 'persistent requires gpt-6.3-astra')
            submit(tty, '/compact', 'Continuity')
            assert sides(lab) == ['source', 'source'], lab.requests
            submit(tty, 'Next main question', 'Primary again')


def check_swarm_exclusion():
    with Lab() as lab:
        lab.configure([policy()], RULE, target=[answer('Forbidden swarm disclosure')])
        with chat(lab, '@developer', '--yolo', '--no-search') as tty:
            submit(tty, '/swarm Review the synthetic fixture', 'refused this request')
            assert sides(lab) == ['source'], lab.requests
            assert '/swarm — for the following user request only' in json.dumps(lab.requests[0][1], ensure_ascii=False)
            assert stored(lab, "SELECT count(*) FROM messages WHERE role='event'") == [(0,)]
            assert stored(lab, 'SELECT provider_key,model,user_turns FROM sessions') == [('primary', 'fixture-model', 0)]


def check_chatgpt_then_discovered_rule():
    """A local rule hands over to ChatGPT, whose next refusal follows the proxy's rule for it."""
    with Lab() as lab:
        port = lab.server.server_port
        catalog = {'providers': [
            {'id': 'chatgpt', 'family': 'inference', 'config': {'on_refusal': {'default': 'openai:gpt-6.2-luna'}},
             'routes': [{'name': 'chatgpt', 'profile': 'chatgpt', 'local_prefix': '/target/'}]},
            {'id': 'openai', 'family': 'inference',
             'routes': [{'name': 'openai', 'profile': 'openai', 'local_prefix': '/source/'}]}]}

        def get(handler):
            body = json.dumps(catalog).encode()
            handler.send_response(200)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        lab.server.RequestHandlerClass.do_GET = get
        lab.configure([policy(), answer('Discovered answered')], target=[answer('ChatGPT answered'), policy()]).write_text(
            f'default_provider: openai\nproxy:\n  url: http://127.0.0.1:{port}\n  token: local-fixture-token\n'
            'providers:\n  openai:\n    model: gpt-6.2-sol\n    on_refusal: chatgpt:gpt-6.2-sol\n')
        with chat(lab, '--no-search') as tty:
            submit(tty, 'First question', 'ChatGPT answered')
            submit(tty, 'Second question', 'Discovered answered')
        assert sides(lab) == ['source', 'target', 'target', 'source'], lab.requests
        assert lab.requests[-1][1]['model'] == 'gpt-6.2-luna', lab.requests[-1]


if __name__ == '__main__':
    check_stream_and_resume()
    check_gate_and_rollback()
    check_continuity()
    check_web_tools()
    check_double_refusal_and_saved_picker()
    check_helper_exclusions()
    check_swarm_exclusion()
    check_chatgpt_then_discovered_rule()
    print('OK: configured refusal boundaries switch chat once, retain the route, and preserve the transcript')
