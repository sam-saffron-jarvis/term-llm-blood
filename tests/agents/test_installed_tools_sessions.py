#!/usr/bin/env python3
"""Exercise approved Go-compatible session recall with a disposable local DB."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from background_fixture import approve_route, calls, replay
from installed_tools_fixture import InstalledToolsFixture, PROFILE, TOOL, enable_profile, send
from teams_fixture import tool_names

SEARCH = 'session_search'
READ = 'session_read'
TOOLS = {SEARCH, READ}
OWN = 'fixture-personal'
OTHER = 'fixture-unrelated'
PROMPT = 'Check synthetic orchard history.'
DONE = 'Synthetic orchard checks complete.'
DECOYS = ('unrelated-agent', 'chat-archived', 'chat-shared', 'chat-child', 'chat-job',
          'chat-telegram', 'chat-other-author', 'chat-case-mismatch', 'provider-hidden',
          'system-hidden', 'call-hidden', 'compaction-hidden', 'tail-hidden', 'secret-hidden')


def seed(fx, *, attributed=False):
    created = fx.run('db', 'init', 'sessions', str(fx.db))
    assert created.returncode == 0, (created.stdout, created.stderr)
    fx.db.chmod(0o600)
    with closing(sqlite3.connect(fx.db)) as db, db:
        assert db.execute('SELECT version FROM schema_version WHERE id=1').fetchone() == (87,)

        def chat(id_, *, agent=PROFILE, mode='chat', origin='tui', archived=0,
                 parent=None, share=None, created_by=''):
            db.execute('INSERT INTO sessions(id,agent,provider,model,mode,origin,archived,parent_id,share,created_by)'
                       ' VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (id_, agent, 'fixture', 'fixture', mode, origin, archived, parent, share, created_by))

        def msg(id_, sequence, role, *parts, tail=0, author=''):
            db.execute('INSERT INTO messages(session_id,sequence,role,parts,text_content,compaction_tail,author_id)'
                       ' VALUES(?,?,?,?,?,?,?)', (id_, sequence, role, json.dumps(parts),
                       '\n'.join(p.get('Text', '') for p in parts), tail, author))

        chat(OWN)
        msg(OWN, 0, 'system', dict(Type='text', Text='system-hidden orchard lantern'))
        msg(OWN, 1, 'user', dict(Type='text', Text='provider-hidden orchard lantern',
                                PromptExcerpt='Visible Orchard note.'))
        msg(OWN, 2, 'assistant', dict(Type='text', Text='provider-hidden orchard lantern'),
            dict(Type='display_text', Text='Verified lantern orchard.'))
        msg(OWN, 3, 'tool', dict(Type='tool_result', Text='call-hidden orchard lantern'))
        msg(OWN, 4, 'user', dict(Type='goal_steering'),
            dict(Type='text', Text='compaction-hidden orchard lantern'))
        msg(OWN, 5, 'assistant', dict(Type='text', Text='tail-hidden orchard lantern'), tail=1)
        msg(OWN, 6, 'assistant', dict(Type='tool_call', ToolCall=dict(Arguments='call-hidden')),
            dict(Type='text', Text='Password = secret-hidden'))
        msg(OWN, 7, 'user', dict(Type='text', Text='A normal ending note.'))
        for i in range(8, 21):
            msg(OWN, i, 'assistant', dict(Type='text', Text='long ' + '雪"' * 3300))
        for id_, label, attrs in (
            (OTHER, 'unrelated-agent', dict(agent='different-fixture')),
            ('archived', 'chat-archived', dict(archived=1)),
            ('shared', 'chat-shared', dict(share='{}')),
            ('child', 'chat-child', dict(parent=OWN)),
            ('job', 'chat-job', dict(mode='ask')),
            ('telegram', 'chat-telegram', dict(origin='telegram')),
            ('other-author', 'chat-other-author', dict(created_by='someone-else')),
            ('case', 'chat-case-mismatch', dict(agent=PROFILE.upper())),
        ):
            chat(id_, **attrs)
            msg(id_, 1, 'user', dict(Type='text', Text=f'{label} orchard lantern'))
        if attributed:
            db.execute("INSERT INTO authors(id,display_name,updated_at) VALUES('fixture','fixture',CURRENT_TIMESTAMP)")
    assert not list(fx.cwd.glob('sessions.db-*'))


def fingerprint(fx):
    return hashlib.sha256(fx.db.read_bytes()).hexdigest(), sorted(p.name for p in fx.cwd.glob('sessions.db*'))


def saved_chat(binary, *, initialize):
    # No SQL fixtures: all rows are written by separate real chat processes.
    lookup = ('lookup_saved', SEARCH, {'scope': 'history', 'query': 'Orchard'})
    prompt = 'Remember the Orchard exhibit.'
    answers = ['Orchard note from the installed guide.', 'Orchard foreign decoy.', 'Orchard unowned decoy.']
    pages = []

    def peer(body, index):
        if index < len(answers):
            assert not tool_names(body)
            return answers[index]
        assert tool_names(body) == TOOLS | {TOOL}
        assert 'decoy' not in json.dumps(body)
        if index == 3:
            return calls(lookup)
        if index == 4:
            output = replay(body, lookup)
            assert output.startswith('{'), output
            result = json.loads(output)
            assert len(result['sessions']) == 1, result
            hit = result['sessions'][0]
            assert hit['best_hit']['snippet'] == answers[0], hit
            pages.append(('read_saved', READ, {'session_id': hit['session_id']}))
            return calls(pages[0])
        if index == 5:
            result = json.loads(replay(body, pages[0]))
            assert [(v['role'], v['text']) for v in result['items']] == [
                ('user', prompt), ('assistant', answers[0])], result
            # Even direct IDs from the disposable DB may not lift profile scope.
            return calls(*forbidden)
        assert index == 6
        for spec in forbidden:
            assert 'not found' in replay(body, spec).lower(), spec
        return DONE

    with InstalledToolsFixture(binary, peer, enabled=(SEARCH, READ)) as fx:
        if initialize:
            result = fx.run('db', 'init', 'sessions', str(fx.db))
            assert result.returncode == 0, result.stderr
        profile = fx.bundle / 'agent.yaml'
        with profile.open('a') as out:
            out.write('session_history: true\n')
        foreign = fx.bundle.parent / 'other-observer'
        foreign.mkdir(mode=0o700)
        # Even the same manifest display name must not confer scope.
        (foreign / 'agent.yaml').write_bytes(profile.read_bytes())
        for agent, answer in zip((PROFILE, foreign.name, None), answers):
            with fx.launch(*(['--no-search'] if agent is None else []), agent=agent) as tty:
                tty.expect_idle(timeout=5)
                send(tty, prompt)
                tty.expect(answer, timeout=5)
                tty.expect_idle(timeout=5)
                assert 'session save failed' not in tty.screen()
                send(tty, '/quit')
        with closing(sqlite3.connect(fx.db.as_uri() + '?mode=ro', uri=True)) as db:
            saved = db.execute('SELECT id, agent FROM sessions ORDER BY number').fetchall()
        assert len(saved) == 3
        forbidden = [('read_scope_' + str(i), READ, {'session_id': row[0]})
                     for i, row in enumerate(saved[1:])]
        with fx.launch() as tty:
            tty.expect_idle(timeout=5)
            send(tty, '/profile on')
            tty.expect('Enable installed profile for this chat?', timeout=5)
            tty.send(b'y')
            tty.expect('Installed profile enabled for this chat.', timeout=5)
            send(tty, 'Recall an earlier note.')
            approve_route(tty, fx, SEARCH, lookup[2], 4, contains=(str(fx.db), PROFILE))
            tty.expect(f'Allow {READ}?', timeout=5)
            approve_route(tty, fx, READ, pages[0][2], 5, contains=(str(fx.db), PROFILE))
            for spec in forbidden:
                approve_route(tty, fx, READ, spec[2], 6, contains=(str(fx.db), PROFILE))
            tty.expect(DONE, timeout=5)
            assert fx.posts == 7 and not fx.invocations()
            send(tty, '/quit')
        assert [row[1] for row in saved] == [PROFILE, foreign.name, None], saved
        assert pages[0][2]['session_id'] == saved[0][0]


def run_history(binary):
    lookup = ('lookup', SEARCH, {'scope': 'history', 'query': 'Orchard LANTERN', 'limit': 4})
    deny = ('denied', SEARCH, lookup[2])
    injected = ('injected', SEARCH, {'scope': 'history', 'path': '/never/from-provider'})
    other = ('other', READ, {'session_id': OTHER, 'at': 'latest'})
    bounded = ('bounded', READ, {'session_id': OWN, 'at': 'latest', 'limit': 20})
    page_from_ref = []

    def wire(body, spec):
        out = replay(body, spec)
        assert all(deco not in out for deco in DECOYS), out[:350]
        return out

    def peer(body, index):
        assert tool_names(body) == TOOLS | {TOOL}, body.get('tools')
        assert fingerprint(fx) == initial, 'a recall operation or denial mutated the store'
        if index == 0:
            return calls(injected)
        if index == 1:
            assert 'argument' in wire(body, injected).lower()
            return calls(lookup)
        if index == 2:
            output = wire(body, lookup)
            page = json.loads(output)
            hit, = page['sessions']
            assert page['scope'] == 'history' and hit['session_id'] == OWN
            assert hit['best_hit']['snippet'] == 'Verified lantern orchard.' and len(output.encode()) <= 4096
            page_from_ref.append(('read_ref', READ, {'at': hit['best_hit']['ref']}))
            return calls(*page_from_ref)
        if index == 3:
            data = json.loads(wire(body, page_from_ref[0]))
            item, = data['items']
            assert data['scope'] == 'history' and data['session_id'] == OWN
            assert item['role'] == 'assistant' and item['text'] == 'Verified lantern orchard.'
            return calls(other)
        if index == 4:
            assert 'not found' in wire(body, other).lower()
            return calls(bounded)
        if index == 5:
            out = wire(body, bounded)
            data = json.loads(out)
            assert data['partial'] and data['limited_by'] == 'bytes' and len(out.encode()) <= 12288, out[:350]
            assert data['items'] and all(item['cut_after'] for item in data['items'])
            return calls(deny)
        assert index == 6 and 'denied by user' in wire(body, deny).lower()
        return DONE

    with InstalledToolsFixture(binary, peer, enabled=(SEARCH, READ)) as fx:
        profile = fx.bundle / 'agent.yaml'
        with profile.open('a', encoding='utf-8') as out:
            out.write('session_history: true\n')
        seed(fx)
        initial = fingerprint(fx)
        with fx.launch() as tty:
            enable_profile(tty, fx)
            send(tty, PROMPT)
            for posts, spec in ((2, lookup), (3, None), (4, other), (5, bounded), (6, deny)):
                fx.wait_request(posts - 1, timeout=5)
                if spec is None:
                    tty.expect(f'Allow {READ}?', timeout=6)
                    spec = page_from_ref[0]
                approve_route(tty, fx, spec[1], spec[2], posts, contains=(str(fx.db), PROFILE),
                              decision=b'n' if spec is deny else b'y')
            tty.expect(DONE, timeout=6)
            tty.expect_idle(timeout=5)
            assert fx.posts == 7 and not fx.invocations()
            send(tty, '/quit')


def check_without_authority(binary, *, opted_in):
    request = ('author_check', SEARCH, {'scope': 'history', 'query': 'orchard'})

    def peer(body, index):
        assert ({SEARCH, READ} & tool_names(body)) == ({SEARCH, READ} if opted_in else set())
        if opted_in and index == 0:
            return calls(request)
        if opted_in:
            assert 'history unavailable' in replay(body, request).lower()
            assert fingerprint(fx) == initial
        return DONE

    with InstalledToolsFixture(binary, peer, enabled=(SEARCH, READ)) as fx:
        with (fx.bundle / 'agent.yaml').open('a', encoding='utf-8') as out:
            out.write(f'session_history: {str(opted_in).lower()}\n')
        seed(fx, attributed=opted_in)
        initial = fingerprint(fx)
        with fx.launch() as tty:
            if opted_in:
                enable_profile(tty, fx)
            else:
                # Establish installed tools are active even though the profile only grants
                # its custom tool and explicitly opts out of recall.
                tty.expect_idle(timeout=5)
                send(tty, '/profile on')
                tty.expect('Enable installed profile for this chat?', timeout=5)
                tty.expect('y/N (Enter or Esc declines)', timeout=3)
                assert TOOL in tty.screen() and SEARCH not in tty.screen() and READ not in tty.screen()
                tty.send(b'y')
                tty.expect('Installed profile enabled for this chat.', timeout=5)
                tty.expect_idle(timeout=5)
            send(tty, PROMPT)
            if opted_in:
                approve_route(tty, fx, SEARCH, request[2], 1, contains=(str(fx.db), PROFILE))
            tty.expect(DONE, timeout=6)
            tty.expect_idle(timeout=5)
            assert fx.posts == (2 if opted_in else 1)
            send(tty, '/quit')


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not __debug__:
        raise SystemExit('usage (assertions enabled): test_installed_tools_sessions.py /absolute/path/to/term-llm')
    saved_chat(sys.argv[1], initialize=True)
    saved_chat(sys.argv[1], initialize=False)
    run_history(sys.argv[1])
    check_without_authority(sys.argv[1], opted_in=False)
    check_without_authority(sys.argv[1], opted_in=True)
    print('OK: per-call grants, scoped read-only Go-compatible session history, bounded visible text and opt-in')
