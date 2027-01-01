#!/usr/bin/env python3
"""Pinned Go developer context stays fixed across provider calls and cold resume."""

import json
import re
import sqlite3

from chat_session_fixture import Terminal
from chatgpt_driver import GPT


START = re.compile(r"^Conversation started at \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC \(UTC\+00:00\)\. This timestamp is fixed and does not update during the conversation\.$")


def developer_items(request):
    return [item["content"] for item in request["input"] if item.get("role") == "developer"]


with GPT() as provider:
    provider.turns = ["initial answer", "continuation", "no plan tool", "no agent"]
    provider.env["TZ"] = "UTC"
    db = provider.root / "transcript.db"
    result = provider.run("--session-db", db, "ask", "@developer", "First question")
    assert result.returncode == 0, result.stderr
    assert b"session could not be saved" not in result.stderr, result.stderr
    context = developer_items(provider.requests[0])
    [start] = [text for text in context if text.startswith("Conversation started at ")]
    assert START.fullmatch(start), start
    [plan] = [text for text in context if text.startswith("<update_plan_guidance>")]
    assert plan.endswith("</update_plan_guidance>"), plan
    roles = [item.get("role") for item in provider.requests[0]["input"]]
    assert roles[-3:] == ["developer", "developer", "user"], roles
    with sqlite3.connect(db) as connection:
        rows = connection.execute("SELECT role,parts FROM messages ORDER BY sequence").fetchall()
    [parts] = [json.loads(value) for role, value in rows if role == "developer"]
    assert parts == [{"Type": "conversation_start", "Text": ""}, {"Type": "text", "Text": start}], parts
    assert "update_plan_guidance" not in str(rows), rows

    provider.env["TZ"] = "Asia/Tokyo"
    result = provider.run("--session-db", db, "ask", "--resume", "Second question")
    assert result.returncode == 0, result.stderr
    assert b"session could not be saved" not in result.stderr, result.stderr
    resumed = developer_items(provider.requests[1])
    assert [text for text in resumed if text.startswith("Conversation started at ")] == [start], resumed
    assert provider.requests[1]["input"][-1]["content"] == "Second question"

    result = provider.run("ask", "@developer", "--tools=none", "No tools requested")
    assert result.returncode == 0, result.stderr
    context = developer_items(provider.requests[2])
    assert any("JST (UTC+09:00)" in text for text in context), context
    assert not any("<update_plan_guidance>" in text for text in context), context

    result = provider.run("ask", "No agent requested")
    assert result.returncode == 0, result.stderr
    assert not any(text.startswith("Conversation started at ") for text in developer_items(provider.requests[3]))


# The same anchor survives ordinary chat follow-ups and a cold PTY resume.
with GPT() as provider:
    provider.turns = ["First chat answer", "Second chat answer", "After resuming"]
    provider.env["TZ"] = "UTC"
    db = provider.root / "chat.db"
    base = [provider.binary, "--session-db", str(db), "chat", "--tools=none"]
    terminal = Terminal(provider.binary, [*base, "@developer"], provider.env, provider.root, 30, 100)
    try:
        terminal.expect_idle()
        terminal.send(b"Open the conversation\r")
        terminal.expect("First chat answer")
        terminal.expect_idle()
        terminal.send(b"Keep the conversation\r")
        terminal.expect("Second chat answer")
        terminal.expect_idle()
        terminal.send(b"/quit\r")
        terminal.finish()
    finally:
        terminal.close()
    assert len(provider.requests) == 2
    [start] = [text for text in developer_items(provider.requests[0]) if START.fullmatch(text)]
    assert [text for text in developer_items(provider.requests[1]) if START.fullmatch(text)] == [start]
    assert "Conversation started at " not in terminal.frame.text()

    provider.env["TZ"] = "Asia/Tokyo"
    terminal = Terminal(provider.binary, [*base, "--resume"], provider.env, provider.root, 30, 100)
    try:
        terminal.expect_idle()
        terminal.send(b"Continue the conversation\r")
        terminal.expect("After resuming")
        terminal.expect_idle()
        terminal.send(b"/quit\r")
        terminal.finish()
    finally:
        terminal.close()
    assert len(provider.requests) == 3
    assert [text for text in developer_items(provider.requests[2]) if START.fullmatch(text)] == [start]
