#!/usr/bin/env python3
import sys

from web_chat_fixture import Chat


with Chat(sys.argv[1]) as c:
    status, headers, body = c.send("First session")
    assert status == 200 and b"response.completed" in body, (status, body)
    first = headers["x-session-id"]

    status, headers, body = c.send("Second session")
    assert status == 200 and b"response.completed" in body, (status, body)
    second = headers["x-session-id"]
    assert first and second and first != second, (first, second)

    status, headers, body = c.send("Second session follow-up", sid=second)
    assert status == 200 and b"response.completed" in body, (status, body)
    assert headers["x-session-id"] == second, headers

    for sid, turns in ((first, 1), (second, 2)):
        activity = c.get(f"/v1/sessions/{sid}/activity")
        assert activity["session_id"] == sid, activity
        assert activity["metrics"]["llm_turns"] == turns, activity
        assert activity["agents"] == [] and activity["jobs"] == [], activity

        children = c.get(f"/v1/sessions/{sid}/children")
        assert children["parent_session_id"] == sid, children
        assert children["children"] == [], children
        assert children["children_truncated"] is False, children
        assert children["revision"] == 0 and children["limit"] == 100, children

    for suffix in ("activity", "children"):
        status, _, body = c.w.get(f"/ui/v1/sessions/missing-session/{suffix}")
        assert status == 404, (suffix, status, body)
