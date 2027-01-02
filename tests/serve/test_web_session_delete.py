import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn
from test_web_skills import install_skill, read_events_url


TOOL_MARKER = 'TOOL_RESULT_MARKER_DELETION_7742'
SKILL_MARKER = 'SKILL_MARKER_DELETION_7731'
OTHER_MARKER = 'OTHER_SESSION_MARKER_8811'


def db_contains_marker(db_path: Path, marker: str) -> list[str]:
    hits = []
    with closing(sqlite3.connect(str(db_path))) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            # Skip FTS5 shadow tables when scanning raw tables; check FTS via MATCH below.
            if table.startswith('messages_fts_'):
                continue
            if table == 'messages_fts':
                try:
                    rows = conn.execute(
                        'SELECT rowid, text_content FROM messages_fts WHERE messages_fts MATCH ?',
                        (marker,),
                    ).fetchall()
                    for row in rows:
                        hits.append(f'messages_fts:{row}')
                except sqlite3.DatabaseError:
                    pass
                continue
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
            for row in rows:
                for col in row:
                    if isinstance(col, bytes):
                        if marker.encode('utf-8') in col:
                            hits.append(f'{table}:{col!r}')
                    elif col is not None and marker in str(col):
                        hits.append(f'{table}:{col}')
    return hits


def invoke_skill(server, sid: str, token: str, name: str, client_id: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        f'{server.url}/v1/sessions/{sid}/skills/invoke',
        data=json.dumps({'name': name, 'arguments': 'check', 'client_message_id': client_id}).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'X-Term-LLM-Session-ID': sid,
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read().decode('utf-8'))


def wait_response_complete(server, accepted: dict, sid: str, token: str) -> None:
    evs = read_events_url(server, accepted['events_url'], sid, token)
    assert any(e.get('type') == 'response.completed' for e in evs), evs


def check_delete_clears_markers_and_preserves_siblings(binary: str) -> None:
    with Fixture(enabled=('shell',)) as fx:
        def handle(body, _):
            msgs = body.get('messages') or []
            last = msgs[-1] if msgs else {}
            if last.get('role') == 'tool':
                return 'Tool finished.'
            text = str(last.get('content') or '')
            if 'read-target-file' in text:
                return ('tool', 'call_target_1', 'shell', {'command': f'printf {TOOL_MARKER}'})
            if 'read-other-file' in text:
                return ('tool', 'call_other_1', 'shell', {'command': f'printf {OTHER_MARKER}'})
            return 'Skill done.'

        with ScriptedProvider(handle) as peer:
            write_provider_config(fx, peer)
            install_skill(fx, 'marker-skill', 'Skill for deletion check', f'Follow {SKILL_MARKER}.')

            proc, log, server = launch_unpinned(
                fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True
            )
            try:
                with send_turn(server, 'read-target-file', agent='developer', token=fx.token) as (_, resp):
                    sid1 = resp.headers['X-Session-ID']
                    finish(events(resp), 'response.completed')

                code, accepted = invoke_skill(server, sid1, fx.token, 'marker-skill', 'skill-msg-1')
                assert code == 202, (code, accepted)
                wait_response_complete(server, accepted, sid1, fx.token)

                with send_turn(server, 'read-other-file', agent='developer', token=fx.token) as (_, resp):
                    sid2 = resp.headers['X-Session-ID']
                    finish(events(resp), 'response.completed')

                # Confirm browser DELETE /v1/sessions/:id is not supported (405, matching Go).
                del_req = urllib.request.Request(
                    f'{server.url}/v1/sessions/{sid1}',
                    headers={'Authorization': f'Bearer {fx.token}'},
                    method='DELETE',
                )
                try:
                    urllib.request.urlopen(del_req, timeout=10)
                    raise AssertionError('DELETE /v1/sessions/:id should return 405')
                except urllib.error.HTTPError as exc:
                    assert exc.code == 405, exc.code
            finally:
                stop_proc(proc, log)

            db = next(fx.root.rglob('sessions.db'))
            assert db_contains_marker(db, TOOL_MARKER), 'expected tool marker in DB before delete'
            assert db_contains_marker(db, SKILL_MARKER), 'expected skill marker in DB before delete'
            assert db_contains_marker(db, OTHER_MARKER), 'expected other session marker in DB before delete'

            p = subprocess.run(
                [binary, 'sessions', 'delete', sid1],
                env=fx.env,
                cwd=fx.workspace,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
            assert 'Deleted session:' in p.stdout, p.stdout

            assert db_contains_marker(db, TOOL_MARKER) == [], f'tool marker survived delete: {db_contains_marker(db, TOOL_MARKER)}'
            assert db_contains_marker(db, SKILL_MARKER) == [], f'skill marker survived delete: {db_contains_marker(db, SKILL_MARKER)}'
            assert db_contains_marker(db, OTHER_MARKER), 'other session marker should remain after deleting sid1'

            with closing(sqlite3.connect(str(db))) as conn:
                sids = [r[0] for r in conn.execute('SELECT id FROM sessions').fetchall()]
                assert sid1 not in sids and sid2 in sids, sids
                leftover = conn.execute(
                    "SELECT key FROM metadata WHERE key LIKE ? OR key LIKE ? OR key LIKE ? OR key = ?",
                    (
                        f'blood.web.rounds.{sid1}.%',
                        f'blood.web.skill.{sid1}.%',
                        f'blood.web.attachments.{sid1}.%',
                        f'blood.web.root.{sid1}',
                    ),
                ).fetchall()
                assert leftover == [], f'leftover blood.web.* rows for {sid1}: {leftover}'

            # Verify `sessions reset --yes` removes the database and WAL/SHM files completely.
            p_reset = subprocess.run(
                [binary, 'sessions', 'reset', '--yes'],
                env=fx.env,
                cwd=fx.workspace,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert p_reset.returncode == 0, (p_reset.returncode, p_reset.stdout, p_reset.stderr)
            assert not db.exists(), f'sessions.db still exists after reset: {db}'
            assert not Path(f'{db}-wal').exists()
            assert not Path(f'{db}-shm').exists()


def check_blood_metadata_prefix_and_rollback(binary: str) -> None:
    def handle(body, _):
        msgs = body.get('messages') or []
        if msgs and msgs[-1].get('role') == 'tool':
            return 'Done.'
        return ('tool', 'call_prefix_1', 'read_file', {'path': 'notes.txt'})

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(fx, 'marker-skill', 'Skill for deletion check', f'Follow {SKILL_MARKER}.')
        (fx.workspace / 'notes.txt').write_text(f'payload {TOOL_MARKER}\n', encoding='utf-8')

        proc, log, server = launch_unpinned(
            fx, binary, ['--default-agent', 'developer', '--yolo', '--no-projects'], auth=True
        )
        try:
            with send_turn(server, 'inspect notes', agent='developer', token=fx.token) as (_, resp):
                sid1 = resp.headers['X-Session-ID']
                finish(events(resp), 'response.completed')
            code, accepted = invoke_skill(server, sid1, fx.token, 'marker-skill', 'client-skill-1')
            assert code == 202, (code, accepted)
            wait_response_complete(server, accepted, sid1, fx.token)
        finally:
            stop_proc(proc, log)

        db = next(fx.root.rglob('sessions.db'))
        sid_prefix = sid1 + 'extra'
        sid_dotted = sid1 + '.sub'

        with closing(sqlite3.connect(str(db))) as conn:
            # Verify Blood actually created rounds, skill, and admit rows for sid1.
            before_keys = [
                r[0]
                for r in conn.execute("SELECT key FROM metadata WHERE key LIKE 'blood.web.%'").fetchall()
            ]
            assert any(k.startswith(f'blood.web.rounds.{sid1}.') for k in before_keys), before_keys
            assert any(k.startswith(f'blood.web.skill.{sid1}.') for k in before_keys), before_keys
            assert any(k.startswith('blood.web.admit.') for k in before_keys), before_keys

            # Add root and attachments rows for sid1 as well.
            conn.execute('INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.root.{sid1}', '/agents'))
            conn.execute(
                'INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)',
                (f'blood.web.attachments.{sid1}.resp_extra', json.dumps([{'marker': TOOL_MARKER}])),
            )

            # Seed two sibling sessions whose IDs start with the exact same letters as sid1.
            for num, sib, client in [(20, sid_prefix, 'sib-client-prefix'), (21, sid_dotted, 'sib-client-dotted')]:
                conn.execute(
                    "INSERT INTO sessions(id, number, name, provider, model, origin, created_at, updated_at) "
                    "VALUES (?, ?, 'sibling', 'openai', 'tiny', 'web', '2027-01-03T00:00:00.000Z', '2027-01-03T00:00:00.000Z')",
                    (sib, num),
                )
                conn.execute(
                    "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, created_at, sequence, compaction_tail, client_message_id, response_id, assistant_segment_ordinal) "
                    "VALUES (?, 'user', '[{\"Type\":\"text\",\"Text\":\"hi\"}]', 'hi', 0, '2027-01-03T00:00:00.000Z', 0, 0, ?, 'resp_sib', -1)",
                    (sib, client),
                )
                conn.execute('INSERT INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.root.{sib}', '/agents'))
                conn.execute('INSERT INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.rounds.{sib}.resp_sib', '[]'))
                conn.execute('INSERT INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.attachments.{sib}.resp_sib', '[]'))
                conn.execute('INSERT INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.skill.{sib}.resp_sib', 'keep'))
                conn.execute('INSERT INTO metadata(key, value) VALUES (?, ?)', (f'blood.web.admit.{client}', '1'))

            # Test transaction atomicity: abort DELETE FROM sessions via trigger and verify metadata rolls back.
            conn.execute(
                "CREATE TRIGGER block_sid1_delete BEFORE DELETE ON sessions "
                f"WHEN OLD.id = '{sid1}' BEGIN SELECT RAISE(ABORT, 'blocked-for-test'); END"
            )
            conn.commit()

        p_fail = subprocess.run(
            [binary, 'sessions', 'delete', sid1],
            env=fx.env,
            cwd=fx.workspace,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert p_fail.returncode != 0, 'delete should fail when trigger aborts'

        with closing(sqlite3.connect(str(db))) as conn:
            still_keys = [
                r[0]
                for r in conn.execute("SELECT key FROM metadata WHERE key LIKE 'blood.web.%'").fetchall()
            ]
            assert f'blood.web.root.{sid1}' in still_keys, 'metadata delete must roll back with session delete'
            assert any(k.startswith(f'blood.web.rounds.{sid1}.') for k in still_keys), still_keys
            assert any(k.startswith(f'blood.web.skill.{sid1}.') for k in still_keys), still_keys
            conn.execute('DROP TRIGGER block_sid1_delete')
            conn.commit()

        # Now delete sid1 for real.
        p_ok = subprocess.run(
            [binary, 'sessions', 'delete', sid1],
            env=fx.env,
            cwd=fx.workspace,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert p_ok.returncode == 0, (p_ok.returncode, p_ok.stdout, p_ok.stderr)

        assert db_contains_marker(db, TOOL_MARKER) == []
        assert db_contains_marker(db, SKILL_MARKER) == []

        with closing(sqlite3.connect(str(db))) as conn:
            after_keys = sorted(
                r[0]
                for r in conn.execute("SELECT key FROM metadata WHERE key LIKE 'blood.web.%'").fetchall()
            )
            expected_sib_keys = sorted([
                f'blood.web.root.{sid_prefix}',
                f'blood.web.rounds.{sid_prefix}.resp_sib',
                f'blood.web.attachments.{sid_prefix}.resp_sib',
                f'blood.web.skill.{sid_prefix}.resp_sib',
                'blood.web.admit.sib-client-prefix',
                f'blood.web.root.{sid_dotted}',
                f'blood.web.rounds.{sid_dotted}.resp_sib',
                f'blood.web.attachments.{sid_dotted}.resp_sib',
                f'blood.web.skill.{sid_dotted}.resp_sib',
                'blood.web.admit.sib-client-dotted',
            ])
            assert after_keys == expected_sib_keys, (after_keys, expected_sib_keys)


def main() -> int:
    binary = sys.argv[1] if len(sys.argv) > 1 else './term-llm'
    check_delete_clears_markers_and_preserves_siblings(binary)
    check_blood_metadata_prefix_and_rollback(binary)
    print('PASS web session delete cleans blood.web.* metadata atomically')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
