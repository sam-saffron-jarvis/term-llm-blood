#!/usr/bin/env python3
"""Swarm member reply limits stay transactional at the 8 KiB UTF-8 boundary.

python3 -B tests/swarm/test_swarm_reply_limits.py ./term-llm

A successful member may return exactly 8192 UTF-8 bytes of Unicode as one clean
JSONL receipt. A reply one byte over the cap fails that member without partial
text. A separate stream that ends after a tempting partial delta is also a
failed member. Neither failure retries the provider, emits partial receipts,
leaks raw provider payloads, or breaks JSONL; failures remain member terminal
rows with resolved provider/model metadata.
"""

from __future__ import annotations

import json
import sys

from swarm_fixture import MODEL, SELECTOR, SwarmFixture

CAP = 8 * 1024
PROMPT = "Reply with the exact synthetic fixture text."
META_KEYS = {"id", "agent", "provider", "model"}
ROW_KEYS = META_KEYS | {"output", "error"}
RAW_EVENT_MARKERS = (
    "response.created",
    "response.output_text.delta",
    "response.completed",
)


def utf8_text(prefix, total, suffix=""):
    """Build nonblank Unicode text whose UTF-8 encoding is exactly total bytes."""
    remaining = total - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8"))
    assert remaining >= 0, (prefix, suffix, total)
    filler = ""
    for char, width in (("世", 3), ("é", 2), ("x", 1)):
        count, remaining = divmod(remaining, width)
        filler += char * count
    assert remaining == 0, (prefix, suffix, total)
    text = prefix + filler + suffix
    assert len(text.encode("utf-8")) == total, (len(text.encode("utf-8")), total)
    assert text and text == text.strip(), (prefix, suffix)
    return text


def created(resp_id):
    return {
        "type": "response.created",
        "response": {"id": resp_id, "status": "in_progress"},
    }


def delta(text):
    return {"type": "response.output_text.delta", "delta": text}


def completed(resp_id):
    return {
        "type": "response.completed",
        "response": {
            "id": resp_id,
            "status": "completed",
            "output": [],
            "usage": {"input_tokens": 3, "output_tokens": 5, "total_tokens": 8},
        },
    }


def swarm_args(fx, *extra):
    return (
        "--config",
        str(fx.config),
        "swarm",
        "--provider",
        SELECTOR,
        "--json",
        "--swarm-tools=none",
        *extra,
    )


def receipts(result, count):
    assert result.stdout.endswith(b"\n"), (
        "stdout is not newline terminated",
        result.stdout,
    )
    text = result.stdout.decode("utf-8")
    assert text.count("\n") == count, (
        "expected one newline-terminated JSON object per member",
        result.stdout,
    )
    rows = []
    for line in text.split("\n")[:-1]:
        assert line and line.lstrip().startswith("{") and line.rstrip().endswith("}"), (
            "broken JSONL line",
            line[:160],
        )
        row = json.loads(line)
        assert isinstance(row, dict), row
        assert set(row) <= ROW_KEYS, ("unexpected receipt keys", row)
        rows.append(row)
    return rows


def check_member(row, member_id, outcome):
    assert set(row) == META_KEYS | {outcome}, row
    assert (row["id"], row["agent"], row["provider"], row["model"]) == (
        member_id,
        "developer",
        "chatgpt",
        MODEL,
    ), row
    value = row[outcome]
    assert isinstance(value, str) and value.strip(), row
    return value


def assert_clean_streams(result):
    combined = result.stdout + result.stderr
    assert b"\x1b" not in combined, ("ANSI control in output", combined[:200])
    assert b"\x00" not in combined, ("NUL in output", combined[:200])


def assert_sanitized(result, fx, private_markers):
    combined = result.stdout + result.stderr
    markers = [
        *RAW_EVENT_MARKERS,
        *private_markers,
        fx.token,
        str(fx.config),
        str(fx.root),
    ]
    for marker in markers:
        assert marker.encode("utf-8") not in combined, (
            "provider or config payload leaked",
            marker,
            combined[:400],
        )


def check_unicode_at_cap(binary):
    text = utf8_text('NEAR-CAP-START-"\\', CAP, "NEAR-CAP-END")
    private_id = "resp_nearcap_private_81f0"
    events = [created(private_id), delta(text), completed(private_id)]

    def reply(body, index):
        return events

    with SwarmFixture(binary, reply) as fx:
        result = fx.run(*swarm_args(fx, PROMPT), timeout=12)
        assert result.returncode == 0, (
            result.returncode,
            result.stdout[-400:],
            result.stderr,
        )
        assert result.stderr == b"", result.stderr
        rows = receipts(result, 1)
        output = check_member(rows[0], "w01", "output")
        assert output == text, ("final Unicode answer changed", len(output), len(text))
        assert len(output.encode("utf-8")) == CAP
        assert fx.gets == 1 and fx.posts == 1 and len(fx.requests) == 1, (
            fx.gets,
            fx.posts,
            len(fx.requests),
        )
        assert fx.requests[0].get("stream") is True, fx.requests[0]
        assert_clean_streams(result)
        assert_sanitized(result, fx, [private_id])


def check_over_cap(binary):
    start = "OVER-CAP-START-CANARY-7a1e-"
    end = "-OVER-CAP-END-CANARY-7a1e"
    text = utf8_text(start, CAP + 1, end)
    private_id = "resp_overcap_private_c02d"
    events = [created(private_id), delta(text), completed(private_id)]

    def reply(body, index):
        return events

    with SwarmFixture(binary, reply) as fx:
        result = fx.run(*swarm_args(fx, PROMPT), timeout=12)
        assert result.returncode == 1, (
            result.returncode,
            result.stdout[-400:],
            result.stderr,
        )
        assert result.stderr.strip() == b"swarm: 1 of 1 members failed", result.stderr
        rows = receipts(result, 1)
        check_member(rows[0], "w01", "error")
        assert fx.gets == 1 and fx.posts == 1 and len(fx.requests) == 1, (
            fx.gets,
            fx.posts,
            len(fx.requests),
        )
        combined = result.stdout + result.stderr
        fragments = (start, end, text[:200], text[-200:])
        for fragment in fragments:
            assert fragment.encode("utf-8") not in combined, (
                "over-cap partial text was committed",
                fragment[:80],
            )
        assert_clean_streams(result)
        assert_sanitized(result, fx, [private_id, *fragments])


def check_incomplete_sse(binary):
    lead = "TEMPTING-PARTIAL-CANARY-5b9c-"
    tail = "this must not commit"
    partial = lead + tail
    private_id = "resp_incomplete_private_64aa"
    events = [
        created(private_id),
        delta(lead),
        delta(tail),
    ]

    def reply(body, index):
        return events

    with SwarmFixture(binary, reply) as fx:
        result = fx.run(*swarm_args(fx, PROMPT), timeout=12)
        assert result.returncode == 1, (
            result.returncode,
            result.stdout[-400:],
            result.stderr,
        )
        assert result.stderr.strip() == b"swarm: 1 of 1 members failed", result.stderr
        rows = receipts(result, 1)
        check_member(rows[0], "w01", "error")
        assert fx.gets == 1 and fx.posts == 1 and len(fx.requests) == 1, (
            fx.gets,
            fx.posts,
            len(fx.requests),
        )
        combined = result.stdout + result.stderr
        for fragment in (partial, lead, tail):
            assert fragment.encode("utf-8") not in combined, (
                "partial text from incomplete SSE was committed",
                fragment,
            )
        assert_clean_streams(result)
        assert_sanitized(result, fx, [private_id, partial, lead, tail])


def check_failure_beside_success(binary):
    answer = "MIXED-SUCCESS-ANSWER"
    partial = "MIXED-PARTIAL-CANARY-2e7a"
    private_ids = ["resp_mixed_ok_11c3", "resp_mixed_cut_22d4"]

    def reply(body, index):
        if index == 0:
            return [created(private_ids[0]), delta(answer), completed(private_ids[0])]
        if index == 1:
            return [created(private_ids[1]), delta(partial)]
        return 500, "unexpected extra POST"

    with SwarmFixture(binary, reply) as fx:
        result = fx.run(
            *swarm_args(fx, "--count", "2", "--concurrency=1", PROMPT),
            timeout=12,
        )
        assert result.returncode == 1, (
            result.returncode,
            result.stdout[-400:],
            result.stderr,
        )
        assert result.stderr.strip() == b"swarm: 1 of 2 members failed", result.stderr
        rows = receipts(result, 2)
        assert [row["id"] for row in rows] == ["w01", "w02"], rows
        assert check_member(rows[0], "w01", "output") == answer, rows[0]
        check_member(rows[1], "w02", "error")
        assert fx.gets == 1 and fx.posts == 2 and len(fx.requests) == 2, (
            fx.gets,
            fx.posts,
            len(fx.requests),
        )
        combined = result.stdout + result.stderr
        assert partial.encode("utf-8") not in combined, combined
        assert_clean_streams(result)
        assert_sanitized(result, fx, [*private_ids, partial])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm")
    BINARY = sys.argv[1]
    check_unicode_at_cap(BINARY)
    check_over_cap(BINARY)
    check_incomplete_sse(BINARY)
    check_failure_beside_success(BINARY)
    print(
        "OK: swarm reply limits enforce the 8 KiB Unicode cap"
        " and incomplete SSE failures as clean terminal rows"
    )
