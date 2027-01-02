#!/usr/bin/env python3
"""Skill instructions persist via canonical main.messages developer rows across
restarts and shared Go<->Blood databases (without relying on blood.web.skill.* metadata).
Runs against both Blood and Go binaries."""

from contextlib import closing
import json
import sqlite3
import sys
import urllib.request

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish
from test_web_default_and_session_agents import launch_unpinned, stop_proc
from test_web_managed_children import ScriptedProvider, write_provider_config
from test_web_model_switch_first_answer import send_turn
from test_web_skills import http_req, install_skill, read_events_url


GO_SKILL_MARKER = 'GO_SCHEMA_SKILL_INSTRUCTIONS_6161'
INVOKED_SKILL_MARKER = 'INVOKED_CANONICAL_SKILL_6262'


def send_continue(server, sid: str, token: str, text: str, prev_rid: str):
    req = urllib.request.Request(
        f'{server.url}/v1/responses',
        data=json.dumps({
            'input': text,
            'previous_response_id': prev_rid,
            'stream': True,
        }).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'X-Term-LLM-Session-ID': sid,
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return finish(events(resp), 'response.completed')


def check_go_developer_skill_row_replayed(binary: str) -> None:
    """A Go-written role='developer' skill_activation row (with empty response_id
    and no blood.web.skill.* metadata) is replayed on follow-up turns, while a
    conversation_start developer row is ignored and neither appears as a UI bubble."""
    seen = []

    def handle(body, _idx):
        seen.append(body.get('messages') or [])
        return 'REPLY_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        flags = ['--yolo', '--no-projects']

        p1, l1, s1 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            with send_turn(s1, 'First turn', token=fx.token) as (_, r):
                sid = r.headers['X-Session-ID']
                finish(events(r), 'response.completed')
        finally:
            stop_proc(p1, l1)

        db = next(fx.root.rglob('sessions.db'))
        with closing(sqlite3.connect(str(db))) as conn:
            max_seq = conn.execute(
                'SELECT COALESCE(MAX(sequence), 0) FROM messages WHERE session_id = ?', (sid,)
            ).fetchone()[0]
            ts = '2027-01-03T00:05:00.000Z'
            # Insert a conversation_start developer row (must NOT be replayed as skill instructions)
            # followed by a Go-format skill_activation developer + user + assistant turn.
            conv_parts = json.dumps([
                {'Type': 'conversation_start', 'Text': ''},
                {'Type': 'text', 'Text': 'CONVERSATION_START_NOISE_9999'},
            ])
            skill_text = f'# Skill: shared-skill\n\n**Source:** user\n**Description:** Shared\n\n---\n\n{GO_SKILL_MARKER}'
            skill_parts = json.dumps([
                {'Type': 'skill_activation', 'Text': '', 'SkillActivation': {'name': 'shared-skill', 'origin': 'user', 'execution': 'main', 'status': 'running'}},
                {'Type': 'text', 'Text': skill_text},
            ])
            user_parts = json.dumps([{'Type': 'text', 'Text': '/shared-skill alpha'}])
            asst_parts = json.dumps([{'Type': 'text', 'Text': 'Skill answered.'}])
            conn.execute(
                "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, created_at, sequence, compaction_tail, client_message_id, response_id, assistant_segment_ordinal) "
                "VALUES (?, 'developer', ?, 'CONVERSATION_START_NOISE_9999', 0, ?, ?, 0, '', '', -1)",
                (sid, conv_parts, ts, max_seq + 1),
            )
            conn.execute(
                "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, created_at, sequence, compaction_tail, client_message_id, response_id, assistant_segment_ordinal) "
                "VALUES (?, 'developer', ?, ?, 0, ?, ?, 0, '', '', -1)",
                (sid, skill_parts, skill_text, ts, max_seq + 2),
            )
            conn.execute(
                "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, created_at, sequence, compaction_tail, client_message_id, response_id, assistant_segment_ordinal) "
                "VALUES (?, 'user', ?, '/shared-skill alpha', 0, ?, ?, 0, 'go-client-1', '', -1)",
                (sid, user_parts, ts, max_seq + 3),
            )
            conn.execute(
                "INSERT INTO messages(session_id, role, parts, text_content, duration_ms, created_at, sequence, compaction_tail, client_message_id, response_id, assistant_segment_ordinal) "
                "VALUES (?, 'assistant', ?, 'Skill answered.', 0, ?, ?, 0, '', 'resp_go_skill_1', 0)",
                (sid, asst_parts, ts, max_seq + 4),
            )
            conn.execute('UPDATE sessions SET transcript_rev = transcript_rev + 3 WHERE id = ?', (sid,))
            conn.commit()

        seen.clear()
        p2, l2, s2 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            code, msgs, _ = http_req('GET', f'{s2.url}/v1/sessions/{sid}/messages', fx.token, sid=sid)
            assert code == 200, (code, msgs)
            assert all(m.get('role') != 'developer' for m in msgs.get('messages', [])), msgs
            last_rid = msgs.get('lastResponseId') or 'resp_go_skill_1'
            send_continue(s2, sid, fx.token, 'Continue after Go skill', last_rid)
            assert seen, 'provider was not called'
            joined = json.dumps(seen[-1])
            assert GO_SKILL_MARKER in joined, seen[-1]
            assert '/shared-skill alpha' in joined, seen[-1]
        finally:
            stop_proc(p2, l2)


def check_invoked_skill_survives_without_blood_metadata(binary: str) -> None:
    """Invoking a skill writes a Go-compatible developer row in main.messages,
    and continuing the chat after removing any blood.web.skill.* metadata still
    sends the skill instructions."""
    seen = []

    def handle(body, _idx):
        seen.append(body.get('messages') or [])
        return 'INVOKED_OK'

    with ScriptedProvider(handle) as peer, Fixture(enabled=('read_file',)) as fx:
        write_provider_config(fx, peer)
        install_skill(fx, 'canon-skill', 'Canonical skill', f'Follow {INVOKED_SKILL_MARKER} for $ARGUMENTS.\n')
        flags = ['--yolo', '--no-projects']

        p1, l1, s1 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            with send_turn(s1, 'Start', token=fx.token) as (_, r):
                sid = r.headers['X-Session-ID']
                finish(events(r), 'response.completed')
            code, acc, _ = http_req(
                'POST', f'{s1.url}/v1/sessions/{sid}/skills/invoke',
                fx.token, sid=sid,
                payload={'name': 'canon-skill', 'arguments': 'beta', 'client_message_id': 'canon-c1'},
            )
            assert code == 202, (code, acc)
            read_events_url(s1, acc['events_url'], sid, fx.token)
            rid = acc['response_id']
        finally:
            stop_proc(p1, l1)

        db = next(fx.root.rglob('sessions.db'))
        with closing(sqlite3.connect(str(db))) as conn:
            dev_rows = conn.execute(
                "SELECT parts, text_content FROM messages WHERE session_id = ? AND role = 'developer'",
                (sid,),
            ).fetchall()
            assert any('skill_activation' in str(p) and INVOKED_SKILL_MARKER in (str(p) + str(t)) for p, t in dev_rows), dev_rows
            conn.execute("DELETE FROM metadata WHERE key LIKE 'blood.web.skill.%'")
            conn.commit()

        seen.clear()
        p2, l2, s2 = launch_unpinned(fx, binary, flags, auth=True)
        try:
            code, msgs, _ = http_req('GET', f'{s2.url}/v1/sessions/{sid}/messages', fx.token, sid=sid)
            assert code == 200, (code, msgs)
            last_rid = msgs.get('lastResponseId') or rid
            send_continue(s2, sid, fx.token, 'Follow up without metadata', last_rid)
            joined = json.dumps(seen[-1])
            assert INVOKED_SKILL_MARKER in joined and 'for beta' in joined, seen[-1]
        finally:
            stop_proc(p2, l2)


def main() -> int:
    binary = sys.argv[1] if len(sys.argv) > 1 else './term-llm'
    check_go_developer_skill_row_replayed(binary)
    check_invoked_skill_survives_without_blood_metadata(binary)
    print('PASS: test_web_skills_go_interop')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
