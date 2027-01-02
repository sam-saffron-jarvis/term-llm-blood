#!/usr/bin/env python3
"""Provider safety refusals, and handing the request to the configured provider."""

from contextlib import closing
import json
import re
import sqlite3

from chatgpt_driver import GPT, sse_chunks


from refusal_fixture import Lab, NOTICE, PROMPT, WHY, answer, call, messages, policy


def refused(lab, result, text, sent=("source",)):
    """The refusal is the answer, and the target never saw the conversation."""
    assert result.returncode != 0 and result.stdout == b"", result
    assert text.encode() in result.stderr, result
    assert tuple(lab.sides) == sent, (lab.sides, result)


def check_proxy_responses():
    # A recognized refusal wins over both reauthorization and backoff.
    for status, payload in (
        (403, {"error": {"code": "cyber_policy", "message": WHY}}),
        (503, {"code": " cyber_policy "}),
        (429, {"code": "invalid_prompt", "detail": f"Invalid prompt: we flagged your input as {WHY}"}),
    ):
        with GPT() as g:
            g.status = status
            g.error_headers = {"Retry-After-Ms": "10"}
            g.raw = json.dumps(payload).encode()
            g.turns = ["unused", lambda handler, _: handler.reply(200, sse_chunks("unexpected retry"), "text/event-stream")]
            result = g.run("ask", "--text", "--no-spinner", "--no-session", PROMPT)
            assert result.returncode != 0 and f"HTTP {status}".encode() in result.stderr, result
            assert len(g.requests) == 1 and b"Retrying" not in result.stderr, (g.requests, result)

    # Negation is ordinary validation, so a 403 still reauthorizes once.
    with GPT() as g:
        g.status = 403
        g.raw = b'{"error":{"code":"invalid_prompt","message":"Your prompt was not flagged."}}'
        g.turns = ["unused", "unused"]
        result = g.run("ask", "--text", "--no-spinner", "--no-session", PROMPT)
        assert result.returncode != 0 and len(g.requests) == 2, result


def check_handover(lab):
    to_backup = "    on_refusal: backup\n"
    # The target answers with the same prompt, and stderr names both models.
    result = lab.ask([policy()], to_backup, target=[answer()])
    assert result.returncode == 0 and result.stdout.strip() == b"handled by the target", result
    assert NOTICE + " (cyber) → backup:backup-model\n".encode() in result.stderr, result
    assert lab.sides == ["source", "target"] and lab.requests[1][1]["model"] == "backup-model", lab.requests
    assert lab.requests[0][1]["input"] == lab.requests[1][1]["input"], lab.requests

    # A category's own target wins, and a model's block replaces its provider's.
    for rule in (
        "    on_refusal: {cyber: backup:special, default: off}\n",
        "    on_refusal: off\n    models: [{id: fixture-model, on_refusal: backup:special}]\n",
    ):
        result = lab.ask([policy()], rule, target=[answer()])
        assert result.returncode == 0 and lab.requests[1][1]["model"] == "special", (rule, result)

    for reply, kind in (
        (messages("refusal", {"category": " Cyber ", "explanation": WHY}), "anthropic"),
        (messages("refusal"), "anthropic"),
        (policy("invalid_prompt", "Invalid prompt: your request was flagged"), "openai"),
        ((403, "application/json", json.dumps({"error": {"code": "cyber_policy", "message": WHY}}).encode()), "openai"),
    ):
        result = lab.ask([reply], to_backup, kind=kind, target=[answer()])
        assert result.returncode == 0 and lab.sides == ["source", "target"], (reply, result)

    # Finished tool results move along; they are not run again.
    result = lab.ask([call("sample.txt"), policy()], to_backup, "--tools", "read_file", target=[answer()])
    assert result.returncode == 0 and lab.sides == ["source", "source", "target"], result
    assert "synthetic fixture" in json.dumps(lab.requests[2][1]["input"]), lab.requests[2]

    # One switch per run: the second refusal is the answer.
    result = lab.ask([policy()], to_backup, target=[policy(message="also refused")],
                     backup="    on_refusal: primary:another-model\n")
    refused(lab, result, "Responses API refused this request: also refused", ("source", "target"))

    # JSON takes back the partial text before it reports the switch.
    partial = {"type": "response.output_text.delta", "delta": "partial"}
    result = lab.ask([policy(before=[partial])], to_backup, target=[answer()], flags=("--json", "--no-session"))
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    kinds = [row["type"] for row in rows]
    at = kinds.index("attempt.discard")
    assert kinds[at - 1:at + 3] == ["text.delta", "attempt.discard", "model.switch", "text.delta"], rows
    assert rows[at]["text_deltas"] == 1 and b"refused" not in result.stderr, rows
    change = rows[at + 1]
    assert change["boundary_id"].endswith(":model-switch:1"), change
    assert {key: change[key] for key in ("from_provider", "from_model", "to_provider", "to_model", "strategy", "refusal")} == {
        "from_provider": "primary", "from_model": "fixture-model", "to_provider": "backup", "to_model": "backup-model",
        "strategy": "refusal", "refusal": {"type": "cyber", "code": "cyber_policy", "message": WHY}}, change
    assert [row["seq"] for row in rows] == list(range(len(rows))), rows


def check_sessions(lab):
    """The saved session records the switch and continues on the new model."""
    db = lab.root / "sessions.db"
    flags = ("--text", "--session-db", str(db))
    rule = "    on_refusal: backup\n"
    result = lab.ask([policy()], rule, target=[answer()], flags=flags)
    assert result.returncode == 0, result
    with closing(sqlite3.connect(db)) as store:
        rows = store.execute("SELECT role,text_content,parts,turn_index FROM messages ORDER BY sequence").fetchall()
        saved = store.execute("SELECT provider_key,model,coalesce(reasoning_effort,''),last_total_tokens,user_turns,"
                              "message_count FROM sessions").fetchall()
    assert [row[0] for row in rows] == ["user", "event", "assistant"] and rows[1][3] == 1, rows
    assert saved == [("backup", "backup-model", "", 0, 1, 2)], saved
    marker = json.loads(rows[1][1])
    assert json.loads(rows[1][2]) == [{"Type": "text", "Text": rows[1][1]}], rows
    assert re.fullmatch(r"toolrun_[0-9a-f]{24}_1:model-switch:1", marker.pop("boundary_id")), marker
    assert marker == {
        "type": "model_swap", "from_provider": "primary", "from_model": "fixture-model", "to_provider": "backup",
        "to_model": "backup-model", "strategy": "refusal", "status": "succeeded",
        "display_text": f"{NOTICE.decode()} (cyber): {WHY}\n↔ Model switch: primary:fixture-model → backup:backup-model (after refusal)",
        "refusal": {"type": "cyber", "code": "cyber_policy", "message": WHY}}, marker

    # A resume stays on the new model and does not send the event; -p still wins.
    result = lab.ask([answer("source")], rule, "--resume=", target=[answer("again")], flags=flags)
    assert result.returncode == 0 and lab.sides == ["target"] and lab.requests[0][1]["model"] == "backup-model", result
    assert "model_swap" not in json.dumps(lab.requests), lab.requests
    result = lab.ask([answer("source")], rule, "--resume=", "-p", "primary:chosen", flags=flags)
    assert result.returncode == 0 and lab.sides == ["source"] and lab.requests[0][1]["model"] == "chosen", result


def check_no_handover(lab):
    """Nothing may reach the target unless a rule allows exactly this case."""
    plain = f"Responses API refused this request: {WHY}"
    rule = "    on_refusal: backup:backup-model\n"
    for settings in (
        "",
        "    on_refusal: off\n",
        "    on_refusal: false\n",
        "    on_refusal: {}\n",
        "    on_refusal: {policy: backup}\n",
        "    on_refusal: {cyber: off, default: backup}\n",
        rule + "    models: [{id: fixture-model, on_refusal: off}]\n",
        rule + "    models: [{id: fixture-model, on_refusal: {policy: backup}}]\n",
    ):
        refused(lab, lab.ask([policy()], settings, target=[answer()]), plain)

    # A target outside its own limits never loads, so nothing is sent at all.
    for backup in ("    enabled: false\n", "    allowed_models: [another-model]\n"):
        result = lab.ask([policy()], rule, backup=backup, target=[answer()])
        assert result.returncode != 0 and b"providers.primary.on_refusal.default: " in result.stderr, result
        assert lab.sides == [], lab.sides

    # The original refusal stays visible when the target cannot be opened.
    result = lab.ask([policy()], rule, key="''", target=[answer()])
    refused(lab, result, f"{plain} (refusal handover failed: ")

    # An error is not a refusal unless the provider says so.
    for message in ("Your request was not flagged", "Flagged field must be boolean", "Unknown field: unflagged."):
        refused(lab, lab.ask([policy("invalid_prompt", message)], rule, target=[answer()]), "invalid or incomplete provider response")
    refused(lab, lab.ask([(403, "application/json", b'{"error":{"code":"forbidden"}}')], rule, target=[answer()]), "HTTP 403")
    statement = "I can't help with that."
    result = lab.ask([answer(statement)], rule, target=[answer()])
    assert result.returncode == 0 and result.stdout.strip() == statement.encode() and lab.sides == ["source"], result

    # The refused attempt had already called a tool.
    result = lab.ask([messages("refusal", tool=True)], rule, "--tools", "read_file", kind="anthropic", target=[answer()])
    refused(lab, result, "Claude refused this request: the provider gave no further reason")
    refused(lab, lab.ask([messages("refusal", complete=False)], rule, kind="anthropic", target=[answer()]),
            "invalid or incomplete provider response")


if __name__ == "__main__":
    check_proxy_responses()
    with Lab() as lab:
        check_no_handover(lab)
        check_handover(lab)
        check_sessions(lab)
    print("OK: refusals hand over only as configured, and nothing is sent otherwise")
