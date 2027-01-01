#!/usr/bin/env python3
"""Run a standalone CLI's live OpenCode Go Responses route on loopback only."""

import json
from pathlib import Path
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from opencode_fixture import OC, finished, resp


BASE = "MuSe-SpArK-Synthetic-44"
SELECTOR = BASE + "-Max"
PROMPT = "Read line two of note.txt."
ARGS = {"path": "note.txt", "start_line": 2, "end_line": 2}
CALL_ID = "call_protocol_read"
GATEWAY = "synthetic-responses-header"
TEXT_PARTS = ("Responses delivered ", "the synthetic café note", " 雪.")


def read_events():
    argument_string = json.dumps(ARGS, separators=(",", ":"))
    split = argument_string.index("note") + 2
    item = {"type": "function_call", "id": "fc_protocol_read", "call_id": CALL_ID,
            "name": "read_file", "arguments": "", "status": "completed"}
    # Neither the item snapshots nor either argument fragment alone suffices.
    return [
        {"type": "response.output_item.added", "output_index": 0,
         "item": {**item, "status": "in_progress"}},
        *({"type": "response.function_call_arguments.delta", "output_index": 0,
           "item_id": item["id"], "delta": part}
          for part in (argument_string[:split], argument_string[split:])),
        {"type": "response.output_item.done", "output_index": 0, "item": item},
    ], item


def sse(events):
    return b"".join(f"event: {event['type']}\r\ndata: {json.dumps(event, ensure_ascii=False)}\r\n\r\n"
                    .encode("utf-8") for event in events)


def text_events():
    delta, completed = resp("".join(TEXT_PARTS))
    return [{**delta, "delta": part} for part in TEXT_PARTS] + [completed]


def check(binary):
    with OC(binary) as f:
        assert list(f.binary.parent.iterdir()) == [f.binary]
        assert not f.binary.is_symlink() and not f.binary.samefile(binary)
        f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=f.url)
        f.config.write_text(f'''default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: "{SELECTOR}"
    base_url: "{f.url}/v1/"
    api_key: "{f.token}"
    allowed_models: ["{SELECTOR}", "{BASE}"]
    headers:
      X-Fixture-Gateway: "{GATEWAY}"
''', encoding="utf-8")
        f.config.chmod(0o600)
        # Ignore metadata even if the direct availability response supplies it.
        f.catalog = {"data": [{"id": SELECTOR.lower(), "protocol": "chat", "limit": {"output": 1}}]}
        copy_marker = f"synthetic note {uuid4().hex} 雪"
        outside_line = "outside the permitted slice " + uuid4().hex
        original = f"{outside_line}\n{copy_marker}\n{outside_line}\n"
        note = f.root / ARGS["path"]
        note.write_text(original, encoding="utf-8")
        call_events, call_item = read_events()

        def ask(turns, *, model, effort=None, tools="read_file"):
            f.requests.clear()
            f.posts.clear()
            f.turns[:] = turns
            run = f.run("ask", "--json", "--no-spinner", "--no-search", "--no-session",
                        "--approval", "prompt", "--tools", tools,
                        "-p", f"opencode-go:{SELECTOR}", PROMPT)
            output = run.stdout + run.stderr
            assert all(marker not in output for marker in (f.token, GATEWAY, copy_marker, outside_line))
            assert [(r["method"], r["path"]) for r in f.requests] == [
                ("GET", "/v1/models"), *[("POST", "/v1/responses")] * len(turns),
            ], (run.returncode, output, [(r["method"], r["path"]) for r in f.requests])
            assert not f.turns, "standalone CLI did not consume all scripted turns"
            session = f.posts[0]["headers"].get("x-opencode-session")
            assert session
            for entry in f.requests:
                hdr = entry["headers"]
                assert hdr.get("authorization") == f"Bearer {f.token}"
                assert hdr.get("x-fixture-gateway") == GATEWAY
                assert hdr.get("x-opencode-client") == "term-llm"
                assert not any(key in hdr for key in ("x-goog-api-key", "x-api-key", "proxy-authorization"))
                if entry["method"] == "GET":
                    assert entry["body"] is None
                    continue
                assert hdr.get("session_id") == hdr.get("x-opencode-session") == session
                assert hdr["accept"] == "text/event-stream"
                assert hdr["content-type"] == "application/json"
                body = entry["body"]
                assert body["model"] == model and body["stream"] is True and body["store"] is False
                assert "reasoning.encrypted_content" in body["include"]
                assert body.get("max_output_tokens") != 1  # Never trust a limit from availability.
                assert {"messages", "stream_options", "previous_response_id"}.isdisjoint(body)
                if effort is None:
                    assert "reasoning" not in body, body
                else:
                    assert body["reasoning"] == {"effort": effort, "summary": "auto"}, body
                expected = {"type": "message", "role": "user", "content": PROMPT}
                assert [m for m in body["input"] if m.get("role") == "user"] == [expected]
                offered = body.get("tools") or []
                if tools == "read_file":
                    assert [(t["type"], t["name"]) for t in offered] == [
                        ("function", "manage_workspace"), ("function", "read_file"),
                    ], offered
                    tool = offered[1]
                    assert tool["name"] == "read_file" and tool["type"] == "function"
                    assert tool["parameters"]["properties"]["path"]["type"] == "string"
                else:
                    assert not offered
                encoded = json.dumps(body, ensure_ascii=False)
                assert all(marker not in encoded for marker in (f.token, GATEWAY, outside_line))
            return run, [json.loads(line) for line in run.stdout.splitlines()]

        def assert_success(run, rows, expected_usage):
            assert run.returncode == 0, (run.stdout, run.stderr)
            assert not any(row["type"] == "error" for row in rows), rows
            # The terminal snapshot repeats the same text; publish it once.
            assert "".join(row["text"] for row in rows if row["type"] == "text.delta") == "".join(TEXT_PARTS)
            assert [(r["input_tokens"], r["output_tokens"]) for r in rows if r["type"] == "usage"] == expected_usage

        run, rows = ask([
            (200, "text/event-stream", sse([*call_events, finished([call_item])])),
            (200, "text/event-stream", sse(text_events())),
        ], model=SELECTOR)
        assert_success(run, rows, [(17, 3), (17, 3)])
        started, completed = [r for r in rows if r["type"] in ("tool.started", "tool.completed")]
        assert started["type"] == "tool.started" and started["args"] == ARGS and started["call_id"] == CALL_ID
        assert completed["type"] == "tool.completed" and completed["success"] is True
        first, second = (p["body"]["input"] for p in f.posts)
        assert copy_marker not in json.dumps(first, ensure_ascii=False)
        assert second[:-2] == first
        call, receipt = second[-2:]
        assert call["type"] == "function_call" and call["call_id"] == CALL_ID
        assert call["name"] == "read_file" and json.loads(call["arguments"]) == ARGS
        assert receipt == {"type": "function_call_output", "call_id": CALL_ID, "output": "2: " + copy_marker}
        assert note.read_text(encoding="utf-8") == original

        # A fresh binding against a catalog miss splits the known suffix and
        # keeps original wire case without changing protocol.
        f.catalog = {"data": [{"id": BASE.lower()}]}
        run, rows = ask([(200, "text/event-stream", sse(text_events()))],
                        model=BASE, effort="Max", tools="none")
        assert_success(run, rows, [(17, 3)])

        # Even with a complete-looking buffered tool call, malformed SSE is
        # terminal. It must not execute that call or retry via another route.
        raw_marker = "synthetic-malformed-response-marker"
        bad = sse(call_events) + f'event: response.completed\r\ndata: {{"broken":"{raw_marker}"\r\n\r\n'.encode()
        run, rows = ask([(200, "text/event-stream", bad)], model=BASE, effort="Max")
        assert run.returncode == 1, (run.stdout, run.stderr)
        error, = [row["message"] for row in rows if row["type"] == "error"]
        # pv_read redacts decoder errors on all native provider streams,
        # including the original pinned OpenCode Go Responses route.
        assert error == "invalid or incomplete provider response; not retried", error
        assert raw_marker not in run.stdout + run.stderr
        assert not any(row["type"].startswith("tool.") or row["type"] in ("text.delta", "usage") for row in rows)
        assert list(f.binary.parent.iterdir()) == [f.binary]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("PASS: standalone Responses stream, authorized read replay, case/suffix routing, malformed SSE is terminal")
