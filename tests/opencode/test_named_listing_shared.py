#!/usr/bin/env python3
"""Listing a named Go profile does not rebind or authorize a shared caller."""

from contextlib import closing
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import receipt, tool_names
from web_agent_parity import http, request_body
from chat_session_fixture import Terminal
from opencode_fixture import answer, call, resp
from test_web_agent_controls import events, finish, text_of
from test_scoped_shared import tool_events
from test_named_scoped_shared import (
    ALLOWED, CANONICAL, CHAT, CHAT_MODEL, DISCOVERY, MOUNTS, PUBLIC, TOKEN,
    WEB, WEB_BASE, WEB_MODEL, Shared, conversation, exec_journey,
)


def scoped_list(fx, key, required, *, require_scoped_get=True):
    """Check UI inputs come from the named connection, never its nearest neighbor."""
    fx.idle()
    result = fx.run('models', '--json', '-p', key)
    paths = [(method, path) for method, path, _, _ in fx.trace]
    assert result.returncode == 0, (key, result.stderr, paths)
    ids = [row['id'] for row in json.loads(result.stdout)]
    assert len(set(ids)) == len(ids) and required <= set(ids) <= set(ALLOWED[key]), (key, ids)
    if not required:
        # The discovery ceiling and the selected YAML allowlist do not intersect.
        assert not ids, (key, ids)
    assert paths[:1] == [('GET', DISCOVERY)], paths
    scoped = ('GET', MOUNTS[key] + '/models')
    if require_scoped_get:
        assert scoped in paths, paths
    assert len(paths) == len(set(paths)) and set(paths[1:]) <= {scoped, ('GET', PUBLIC)}, paths
    for _, path, headers, body in fx.trace:
        assert body is None and not {'proxy-authorization', 'cookie', 'x-api-key', 'x-fixture-direct'} & headers.keys()
        assert headers.get('authorization') == (None if path == PUBLIC else ['Bearer ' + TOKEN])
    fx.trace.clear()
    return ids


def web_journey(fx, selected):
    # Use a listed base and explicitly select its existing, permitted effort.
    # Listing itself need not advertise effort metadata for a valid selection.
    selector = selected + '-high'
    assert selector == WEB_MODEL
    sid = previous = ''
    history = []
    with (fx.serve(fx.binary, profile=False, extra=('-p', f'{WEB}:{selector}')) as server,
          watch_effect(fx.read_path, opens=True) as opened):
        def post(prompt, *, provider=WEB, model=selector, new=False):
            data, key = request_body('', prompt, previous='' if new else previous)
            data.update(provider=provider, model=model)
            return http(server, fx, 'POST', '/v1/responses', body=data,
                        sid='' if new else sid, request_id=key)

        for prompt, reply in (('Remember ultramarine.', 'Noted ultramarine.'),
                              ('Which color?', 'Ultramarine.')):
            other, = scoped_list(fx, CHAT, {CHAT_MODEL})
            # The startup selection remains the Web inventory even after
            # listing the other alias. An inventory read is not a rebind.
            with http(server, fx, 'GET', '/v1/models') as response:
                assert response.status == 200
                assert [row['id'] for row in json.load(response)['data']] == [selector]
            with http(server, fx, 'GET', '/v1/providers') as response:
                assert response.status == 200
                provider, = json.load(response)['data']
                assert provider['name'] == WEB and provider['default_model'] == selector
            fx.idle()
            for override in ({'provider': CHAT, 'model': other}, {'provider': CANONICAL},
                             {'model': selected}):
                with post('Do not change the startup selection.', **override) as response:
                    assert response.status == 400, response.status
                fx.idle()

            if previous:
                # Nearby discovery rows still grant this model and public
                # metadata is unchanged. Only the selected grant was revoked.
                fx.grants[WEB] = [other]
                fx.revision += 1
                try:
                    scoped_list(fx, WEB, set(), require_scoped_get=False)
                    scoped_list(fx, CHAT, {other})
                    with post('Do not invoke after revocation.') as response:
                        refused = finish(events(response), 'response.failed')
                    assert not text_of(refused)
                    fx.no_secrets(json.dumps(refused))
                    (method, path, headers, body), = fx.trace
                    assert (method, path, body) == ('GET', DISCOVERY, None)
                    assert headers.get('authorization') == ['Bearer ' + TOKEN]
                    fx.trace.clear()
                finally:
                    fx.grants[WEB] = ALLOWED[WEB]
                    fx.revision += 1
                scoped_list(fx, WEB, {selected})

            fx.queue(WEB, resp(reply))
            with post(prompt) as response:
                result = finish(events(response), 'response.completed')
                next_sid, rid = response.headers['X-Session-ID'], response.headers['X-Response-ID']
                assert next_sid and (not sid or sid == next_sid) and rid and rid != previous
                assert text_of(result) == reply and result[-1]['response']['id'] == rid
                fx.no_secrets(json.dumps(result))
                sid, previous = next_sid, rid
            body = fx.take(WEB)
            history.append(('user', prompt))
            assert conversation(body['input']) == history and not body.get('tools')
            history.append(('assistant', reply))

        fx.queue(WEB, tool_events('read_file', {'path': fx.read_path.name}, 'call_ungranted'))
        with post('Do not run an unsolicited tool.', new=True) as response:
            denied = finish(events(response), 'response.failed')
        body = fx.take(WEB)
        assert not body.get('tools') and not opened()
        assert not any(row['type'].startswith(('response.approval.', 'response.tool_exec.')) for row in denied)
        assert fx.read_value not in json.dumps(body) + json.dumps(denied)


def chat_journey(fx, selected):
    target = fx.workspace / 'workbench.txt'
    draft, reviewed = 'status: draft', 'status: reviewed'
    target.write_text(draft + '\n', encoding='utf-8')
    pin = f'{CHAT}:{selected}'
    args = [str(fx.binary), 'chat', '-p', pin, '--no-session', '--no-search', '--tools', 'edit_file', '--approval', 'prompt']
    history = []
    with closing(Terminal(str(fx.binary), args, fx.env, fx.workspace, 34, 160)) as tty:
        tty.expect_idle(timeout=5)
        tty.send(f'/model {pin}\r'.encode())
        tty.expect(f'Model: {pin}', timeout=5)
        fx.idle()
        for index, (prompt, reply, decision) in enumerate((
            ('Consider an edit to the note.', 'Edit declined.', b'n'),
            ('Apply the same edit now.', 'Edit approved.', b'y'),
        )):
            allowed = scoped_list(fx, WEB, {WEB_BASE})
            other = next(item for item in allowed if item == WEB_BASE)
            # The same adapter and another alias's successful list are not
            # grounds to select this model on the pinned alias.
            tty.send(f'/model {CHAT}:{other}\r'.encode())
            tty.expect('allowed_models', timeout=5)
            fx.idle()
            tty.send(b'/model\r')
            tty.expect(f'Current model: {pin}', timeout=5)
            fx.idle()

            ident = f'call_workbench_{index}'
            action = dict(path=target.name, old_text=draft, new_text=reviewed)
            fx.queue(CHAT, call('edit_file', action, ident))
            fx.queue(CHAT, answer(reply))
            tty.send((prompt + '\r').encode())
            tty.expect('Allow edit_file?', timeout=5)
            assert target.name in tty.screen() and target.read_text(encoding='utf-8') == draft + '\n'
            history.append(('user', prompt))
            body = fx.take(CHAT, pending=1)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            tty.send(decision)
            tty.expect(reply, timeout=5)
            tty.expect_idle(timeout=5)
            body = fx.take(CHAT, fresh=False)
            assert tool_names(body) == {'edit_file', 'manage_workspace'} and conversation(body['messages']) == history
            output = receipt(body['messages'], ident, 'edit_file', action)
            if decision == b'y':
                assert output.startswith(f'Edited {target.resolve()}:') and target.read_text(encoding='utf-8') == reviewed + '\n'
            else:
                assert 'access denied' in output.lower() and target.read_text(encoding='utf-8') == draft + '\n'
            history.append(('assistant', reply))
        tty.send(b'/quit\r')
        tty.finish(timeout=4)
        fx.no_secrets(tty.screen())


def check(binary):
    # The scoped peer inherits the web agent fixture's short private /tmp root, fresh home and
    # non-forwarding loopback proxy. Only the supplied executable is copied.
    with Shared(binary) as fx:
        ids = scoped_list(fx, WEB, {WEB_BASE})
        web_journey(fx, next(item for item in ids if item == WEB_BASE))
        model, = scoped_list(fx, CHAT, {CHAT_MODEL})
        chat_journey(fx, model)
        scoped_list(fx, CHAT, {model})
        exec_journey(fx)


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(Path(sys.argv[1]))
    print('PASS: scoped listing preserves repeated Web/PTY policy, explicit edit approval and print-only exec')
