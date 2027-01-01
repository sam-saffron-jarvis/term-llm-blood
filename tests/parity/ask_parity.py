#!/usr/bin/env python3
"""Go vs Blood `ask` CLI parity test harness.

Compares the prebuilt Go `term-llm ask` CLI (independent control) against the
Blood `blood-term ask` executable on identical local-only prompts, piped stdin,
literal `-m` system prompts, and `read_file` tool loops using synthetic files,
temporary isolated config/environment, and a Python stdlib OpenAI-compatible
HTTP server. Both clients must request streaming and receive compatible SSE
(`text/event-stream`) envelopes.

Invariants:
- No user config, no user home state, no secrets, no external network, no
  charges, and no fake Go stand-in.
- Compares meaningful semantics (prompt, stdin framing, system prompt, model
  tag, max_tokens, tool schema, tool call/result history, final text, exit
  status, and HTTP request count) without assuming identical stream timing.
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Any, Callable


DEFAULT_SDK_PATH = os.environ.get("BLOOD", shutil.which("blood") or "blood")
DEFAULT_CACHE_BUILD_DIR = str(pathlib.Path.home() / ".cache" / "blood-cli-ask-comparison")
DEFAULT_TIMEOUT_SECONDS = 20.0
SYNTHETIC_MODEL_TAG = "qwen3.8:27b-instruct"


@dataclass
class RecordedRequest:
    method: str
    path: str
    body: dict[str, Any]
    envelope: str  # "sse" or "json"


@dataclass
class ScriptedTurn:
    kind: str  # "tool_call" or "text"
    text: str = ""
    tool_call_id: str = ""
    tool_name: str = ""
    tool_arguments: str = "{}"


TurnFactory = Callable[[int, dict[str, Any]], ScriptedTurn]


class LocalParityServer:
    """Ephemeral 127.0.0.1 OpenAI-compatible server supporting SSE and JSON."""

    def __init__(self, turn_factory: TurnFactory) -> None:
        self._turn_factory = turn_factory
        self._lock = threading.Lock()
        self.requests: list[RecordedRequest] = []
        self._turn_index = 0
        self._server = self._build_server()
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self) -> "LocalParityServer":
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)

    def _next_turn(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, str, ScriptedTurn]:
        envelope = "sse" if bool(body.get("stream")) else "json"
        with self._lock:
            idx = self._turn_index
            self._turn_index += 1
            self.requests.append(RecordedRequest(method=method, path=path, body=body, envelope=envelope))
        turn = self._turn_factory(idx, body)
        return idx, envelope, turn

    def _build_server(self) -> http.server.ThreadingHTTPServer:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_bytes(self, status: int, content_type: str, payload: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                body = json.dumps({"error": {"message": f"method not allowed for {self.path}"}}).encode("utf-8")
                self._send_bytes(405, "application/json", body)

            def do_POST(self) -> None:
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    body = json.dumps({"error": {"message": f"unexpected path: {self.path}"}}).encode("utf-8")
                    self._send_bytes(404, "application/json", body)
                    return

                length_header = self.headers.get("Content-Length")
                if length_header is None:
                    body = json.dumps({"error": {"message": "missing Content-Length"}}).encode("utf-8")
                    self._send_bytes(400, "application/json", body)
                    return

                raw = self.rfile.read(int(length_header))
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    body = json.dumps({"error": {"message": f"invalid JSON: {exc}"}}).encode("utf-8")
                    self._send_bytes(400, "application/json", body)
                    return

                idx, envelope, turn = parent._next_turn("POST", self.path, parsed)
                model = str(parsed.get("model") or SYNTHETIC_MODEL_TAG)
                cmpl_id = f"chatcmpl-parity-{idx + 1}"

                if envelope == "sse":
                    payload = _encode_sse_turn(cmpl_id, model, turn)
                    self._send_bytes(200, "text/event-stream; charset=utf-8", payload)
                else:
                    payload = _encode_json_turn(cmpl_id, model, turn)
                    self._send_bytes(200, "application/json", payload)

        return http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def _encode_sse_turn(cmpl_id: str, model: str, turn: ScriptedTurn) -> bytes:
    chunks: list[dict[str, Any]] = []
    if turn.kind == "tool_call":
        args = turn.tool_arguments
        mid = len(args) // 2
        part1 = args[:mid]
        part2 = args[mid:]
        chunks.append({
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [{
                        "index": 0,
                        "id": turn.tool_call_id,
                        "type": "function",
                        "function": {"name": turn.tool_name, "arguments": part1},
                    }],
                },
                "finish_reason": None,
            }],
        })
        if part2:
            chunks.append({
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [{
                    "index": 0,
                    "delta": {
                        "tool_calls": [{
                            "index": 0,
                            "function": {"arguments": part2},
                        }],
                    },
                    "finish_reason": None,
                }],
            })
        chunks.append({
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        })
    elif turn.kind == "text":
        chunks.append({
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": turn.text},
                "finish_reason": None,
            }],
        })
        chunks.append({
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        })
    else:
        raise ValueError(f"unsupported turn kind: {turn.kind!r}")

    lines = [f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def _encode_json_turn(cmpl_id: str, model: str, turn: ScriptedTurn) -> bytes:
    if turn.kind == "tool_call":
        payload = {
            "id": cmpl_id,
            "object": "chat.completion",
            "model": model,
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "index": 0,
                        "id": turn.tool_call_id,
                        "type": "function",
                        "function": {"name": turn.tool_name, "arguments": turn.tool_arguments},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
        }
    elif turn.kind == "text":
        payload = {
            "id": cmpl_id,
            "object": "chat.completion",
            "model": model,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": turn.text},
                "finish_reason": "stop",
            }],
        }
    else:
        raise ValueError(f"unsupported turn kind: {turn.kind!r}")
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


@dataclass
class RunResult:
    client: str  # "go" or "blood"
    cmd: list[str]
    returncode: int
    stdout: str
    stderr: str
    requests: list[RecordedRequest]


@dataclass
class InvocationSpec:
    shared_args: list[str]
    stdin_text: str | None = None
    work_files: dict[str, str] = field(default_factory=dict)
    tools_enabled: bool = False


def _clean_env(temp_root: pathlib.Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(temp_root),
        "XDG_CONFIG_HOME": str(temp_root / "config"),
        "XDG_DATA_HOME": str(temp_root / "data"),
        "XDG_CACHE_HOME": str(temp_root / "cache"),
        "XDG_STATE_HOME": str(temp_root / "state"),
        "TERM": "dumb",
        "NO_COLOR": "1",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    if extra:
        env.update(extra)
    return env


def _populate_work_dir(work_dir: pathlib.Path, files: dict[str, str]) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    for rel_path, content in files.items():
        target = work_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _write_temp_go_config(temp_root: pathlib.Path, base_url: str) -> None:
    cfg_dir = temp_root / "config" / "term-llm"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "config.yaml"
    cfg_path.write_text(
        (
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            f"    base_url: {base_url}\n"
            f"    model: {SYNTHETIC_MODEL_TAG}\n"
        ),
        encoding="utf-8",
    )


def run_client(
    *,
    client: str,
    binary: pathlib.Path,
    spec: InvocationSpec,
    turn_factory: TurnFactory,
    output_mode: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> RunResult:
    with LocalParityServer(turn_factory) as server:
        with tempfile.TemporaryDirectory(prefix=f"parity-{client}-") as td:
            root = pathlib.Path(td)
            work_dir = root / "work"
            _populate_work_dir(work_dir, spec.work_files)

            if client == "go":
                _write_temp_go_config(root, server.base_url)
                go_control_flags = ["--no-session", "--skills", "none", output_mode or "--porcelain"]
                if spec.tools_enabled:
                    # Go requires explicit non-interactive approval to read a temp workspace.
                    go_control_flags.append("--yolo")
                cmd = [str(binary), "ask", *go_control_flags, *spec.shared_args]
                env = _clean_env(root)
            elif client == "blood":
                mode_flags = [output_mode] if output_mode else []
                cmd = [str(binary), "ask", *mode_flags, *spec.shared_args]
                env = _clean_env(root, extra={"BLOOD_BASE_URL": server.base_url})
            else:
                raise ValueError(f"unknown client: {client!r}")

            kwargs: dict[str, Any] = {
                "cwd": str(work_dir),
                "env": env,
                "text": True,
                "capture_output": True,
                "timeout": timeout,
            }
            if spec.stdin_text is None:
                kwargs["stdin"] = subprocess.DEVNULL
            else:
                kwargs["input"] = spec.stdin_text

            proc = subprocess.run(cmd, **kwargs)
            return RunResult(
                client=client,
                cmd=cmd,
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                requests=list(server.requests),
            )


def normalize_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content")
        if content is None:
            content = ""
        entry: dict[str, Any] = {"role": role, "content": content}
        if role == "assistant" and msg.get("tool_calls"):
            calls: list[dict[str, Any]] = []
            for tc in msg["tool_calls"]:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments", "")
                try:
                    parsed_args: Any = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except Exception:
                    parsed_args = raw_args
                calls.append({
                    "id": tc.get("id", ""),
                    "type": tc.get("type", "function"),
                    "name": fn.get("name", ""),
                    "arguments": parsed_args,
                })
            entry["tool_calls"] = calls
        if role == "tool":
            entry["tool_call_id"] = msg.get("tool_call_id", "")
        normalized.append(entry)
    return normalized


def normalize_tools(tools: Any) -> list[dict[str, Any]]:
    if not tools:
        return []
    out: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool.get("function") or {}
        out.append({
            "type": tool.get("type", "function"),
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
            "parameters": fn.get("parameters"),
        })
    return out


def normalize_stdout(stdout: str) -> str:
    return stdout.rstrip("\n")


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _assert_eq(label: str, actual: Any, expected: Any) -> None:
    if actual != expected:
        raise AssertionError(
            f"{label} mismatch:\n"
            f"  actual  : {json.dumps(actual, ensure_ascii=False, sort_keys=True)}\n"
            f"  expected: {json.dumps(expected, ensure_ascii=False, sort_keys=True)}"
        )


def _digest_tool_content(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]


def _make_read_file_factory(
    *,
    call_id: str,
    read_args: dict[str, Any],
    answer_prefix: str,
) -> TurnFactory:
    def factory(turn_idx: int, body: dict[str, Any]) -> ScriptedTurn:
        if turn_idx == 0:
            return ScriptedTurn(
                kind="tool_call",
                tool_call_id=call_id,
                tool_name="read_file",
                tool_arguments=json.dumps(read_args, separators=(",", ":")),
            )
        messages = body.get("messages") or []
        tool_msgs = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == call_id]
        if not tool_msgs:
            return ScriptedTurn(kind="text", text=f"{answer_prefix}:MISSING_TOOL_RESULT")
        tool_content = str(tool_msgs[-1].get("content", ""))
        system_msgs = [m for m in messages if m.get("role") == "system"]
        user_msgs = [m for m in messages if m.get("role") == "user"]
        sys_digest = _digest_tool_content(str(system_msgs[0].get("content", ""))) if system_msgs else "nosys"
        user_digest = _digest_tool_content(str(user_msgs[0].get("content", ""))) if user_msgs else "nouser"
        tool_digest = _digest_tool_content(tool_content)
        compact = tool_content.replace("\n", " | ")
        return ScriptedTurn(
            kind="text",
            text=f"{answer_prefix} sys={sys_digest} user={user_digest} tool={tool_digest} :: {compact}",
        )

    return factory


def _assert_sse_requests(result: RunResult) -> None:
    for idx, req in enumerate(result.requests):
        label = f"{result.client} req[{idx}]"
        _assert(req.body.get("stream") is True, f"{label} must request SSE with stream=true")
        _assert_eq(f"{label}.envelope", req.envelope, "sse")
        _assert(req.path.endswith("/chat/completions"), f"{label}.path={req.path!r}")


# ---------------------------------------------------------------------------
# Parity Scenarios
# ---------------------------------------------------------------------------

def scenario_prompt_stdin_system_and_read_file(
    go_bin: pathlib.Path | None,
    blood_bin: pathlib.Path | None,
) -> dict[str, Any]:
    """Core end-to-end parity: prompt + piped stdin + literal -m + read_file tool loop."""
    system_prompt = 'Rules: cite "exact" lines verbatim; marker Ω.'
    stdin_text = "stdin_alpha=101\nstdin_beta=202"
    question_args = ["Read", "notes/report.txt", "and", "report", 'quoted "values".']
    expected_user = (
        "<<<<< STDIN >>>>>\n"
        "stdin_alpha=101\n"
        "stdin_beta=202\n"
        "<<<<< END STDIN >>>>>\n\n"
        'Read notes/report.txt and report quoted "values".'
    )
    work_files = {
        "notes/report.txt": 'title="Synthetic Parity Ω"\ncount=42\nstatus=green\n',
    }
    expected_tool_content = (
        '1: title="Synthetic Parity Ω"\n'
        "2: count=42\n"
        "3: status=green\n"
        "4: "
    )

    spec = InvocationSpec(
        shared_args=[
            "-p", f"ollama:{SYNTHETIC_MODEL_TAG}",
            "-m", system_prompt,
            "--max-turns", "4",
            "--max-output-tokens", "256",
            "--tools", "read_file",
            *question_args,
        ],
        stdin_text=stdin_text,
        work_files=work_files,
        tools_enabled=True,
    )
    call_id = "call_parity_read_01"
    factory = _make_read_file_factory(
        call_id=call_id,
        read_args={"path": "notes/report.txt"},
        answer_prefix="PARITY_READ_OK",
    )

    results: dict[str, RunResult] = {}
    for client, binary in (("go", go_bin), ("blood", blood_bin)):
        if binary is None:
            continue
        res = run_client(client=client, binary=binary, spec=spec, turn_factory=factory)
        results[client] = res
        _assert_eq(f"{client} returncode", res.returncode, 0)
        _assert_eq(f"{client} stderr", res.stderr, "")
        _assert(res.stdout.endswith("\n"), f"{client} stdout must end with newline: {res.stdout!r}")
        _assert_eq(f"{client} http_requests", len(res.requests), 2)
        _assert_sse_requests(res)

        req0 = res.requests[0].body
        req1 = res.requests[1].body
        _assert_eq(f"{client} req0.model", req0.get("model"), SYNTHETIC_MODEL_TAG)
        _assert_eq(f"{client} req0.max_tokens", req0.get("max_tokens"), 256)
        _assert_eq(f"{client} req1.model", req1.get("model"), SYNTHETIC_MODEL_TAG)
        _assert_eq(f"{client} req1.max_tokens", req1.get("max_tokens"), 256)

        tools0 = normalize_tools(req0.get("tools"))
        _assert_eq(f"{client} req0.tools_count", len(tools0), 1)
        _assert_eq(f"{client} req0.tool_name", tools0[0]["name"], "read_file")

        msgs0 = normalize_messages(req0.get("messages") or [])
        _assert_eq(
            f"{client} req0.messages",
            msgs0,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": expected_user},
            ],
        )

        msgs1 = normalize_messages(req1.get("messages") or [])
        _assert_eq(
            f"{client} req1.messages",
            msgs1,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": expected_user},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": call_id,
                        "type": "function",
                        "name": "read_file",
                        "arguments": {"path": "notes/report.txt"},
                    }],
                },
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": expected_tool_content,
                },
            ],
        )
        _assert(
            '1: title="Synthetic Parity Ω"' in normalize_stdout(res.stdout),
            f"{client} final stdout missing tool result content: {res.stdout!r}",
        )

    if "go" in results and "blood" in results:
        g, b = results["go"], results["blood"]
        _assert_eq("parity.req0.model", b.requests[0].body.get("model"), g.requests[0].body.get("model"))
        _assert_eq("parity.req0.max_tokens", b.requests[0].body.get("max_tokens"), g.requests[0].body.get("max_tokens"))
        _assert_eq("parity.req0.tools", normalize_tools(b.requests[0].body.get("tools")), normalize_tools(g.requests[0].body.get("tools")))
        _assert_eq("parity.req0.messages", normalize_messages(b.requests[0].body.get("messages") or []), normalize_messages(g.requests[0].body.get("messages") or []))
        _assert_eq("parity.req1.messages", normalize_messages(b.requests[1].body.get("messages") or []), normalize_messages(g.requests[1].body.get("messages") or []))
        _assert_eq("parity.final_text", normalize_stdout(b.stdout), normalize_stdout(g.stdout))

    return _summarize_results(results)


def scenario_file_mutation_changes_answer_and_pagination(
    go_bin: pathlib.Path | None,
    blood_bin: pathlib.Path | None,
) -> dict[str, Any]:
    """Changing only the target file changes the tool result and final answer identically."""
    system_prompt = "Read requested lines only."
    stdin_text = "context: mutation check\n"
    read_args = {"path": "metrics.txt", "start_line": 2, "end_line": 3}
    call_id = "call_parity_page_01"

    variants = {
        "v1": {
            "content": "header=v1\nmetric_a=111\nmetric_b=222\nfooter=end\n",
            "expected_tool": "2: metric_a=111\n3: metric_b=222",
        },
        "v2": {
            "content": "header=v1\nmetric_a=777\nmetric_b=888\nfooter=end\n",
            "expected_tool": "2: metric_a=777\n3: metric_b=888",
        },
    }

    runs: dict[str, dict[str, RunResult]] = {"v1": {}, "v2": {}}
    for variant, info in variants.items():
        spec = InvocationSpec(
            shared_args=[
                "-p", f"ollama:{SYNTHETIC_MODEL_TAG}",
                "-m", system_prompt,
                "--max-turns", "4",
                "--tools", "read_file",
                "Inspect lines 2-3 of metrics.txt",
            ],
            stdin_text=stdin_text,
            work_files={"metrics.txt": info["content"]},
            tools_enabled=True,
        )
        factory = _make_read_file_factory(
            call_id=call_id,
            read_args=read_args,
            answer_prefix="PAGED_ANSWER",
        )
        for client, binary in (("go", go_bin), ("blood", blood_bin)):
            if binary is None:
                continue
            res = run_client(client=client, binary=binary, spec=spec, turn_factory=factory)
            runs[variant][client] = res
            _assert_eq(f"{client}.{variant}.returncode", res.returncode, 0)
            _assert_eq(f"{client}.{variant}.http_requests", len(res.requests), 2)
            _assert_sse_requests(res)
            msgs1 = normalize_messages(res.requests[1].body.get("messages") or [])
            tool_msg = msgs1[-1]
            _assert_eq(f"{client}.{variant}.tool_role", tool_msg["role"], "tool")
            _assert_eq(f"{client}.{variant}.tool_call_id", tool_msg["tool_call_id"], call_id)
            _assert_eq(f"{client}.{variant}.tool_content", tool_msg["content"], info["expected_tool"])

    for client in ("go", "blood"):
        if client in runs["v1"] and client in runs["v2"]:
            ans1 = normalize_stdout(runs["v1"][client].stdout)
            ans2 = normalize_stdout(runs["v2"][client].stdout)
            _assert(ans1 != ans2, f"{client} answer must change when only metrics.txt changes: {ans1!r}")

    for variant in ("v1", "v2"):
        if "go" in runs[variant] and "blood" in runs[variant]:
            g, b = runs[variant]["go"], runs[variant]["blood"]
            _assert_eq(
                f"parity.{variant}.req1.messages",
                normalize_messages(b.requests[1].body.get("messages") or []),
                normalize_messages(g.requests[1].body.get("messages") or []),
            )
            _assert_eq(
                f"parity.{variant}.final_text",
                normalize_stdout(b.stdout),
                normalize_stdout(g.stdout),
            )

    return {
        "v1": _summarize_results(runs["v1"]),
        "v2": _summarize_results(runs["v2"]),
    }


def scenario_no_tools_default_text_only(
    go_bin: pathlib.Path | None,
    blood_bin: pathlib.Path | None,
) -> dict[str, Any]:
    """Without --tools, neither client advertises tools and both return identical text."""
    system_prompt = "Reply concisely."
    stdin_text = "key=value"
    spec = InvocationSpec(
        shared_args=[
            "-p", f"ollama:{SYNTHETIC_MODEL_TAG}",
            "-m", system_prompt,
            "Echo confirmation",
        ],
        stdin_text=stdin_text,
        tools_enabled=False,
    )

    def factory(turn_idx: int, body: dict[str, Any]) -> ScriptedTurn:
        msgs = body.get("messages") or []
        tools = body.get("tools") or []
        return ScriptedTurn(
            kind="text",
            text=f"NO_TOOLS_OK turns={turn_idx + 1} tools={len(tools)} msgs={len(msgs)}",
        )

    results: dict[str, RunResult] = {}
    for client, binary in (("go", go_bin), ("blood", blood_bin)):
        if binary is None:
            continue
        res = run_client(client=client, binary=binary, spec=spec, turn_factory=factory)
        results[client] = res
        _assert_eq(f"{client} returncode", res.returncode, 0)
        _assert_eq(f"{client} stderr", res.stderr, "")
        _assert_eq(f"{client} http_requests", len(res.requests), 1)
        _assert_sse_requests(res)
        _assert_eq(f"{client} req0.tools", normalize_tools(res.requests[0].body.get("tools")), [])
        _assert_eq(f"{client} final_text", normalize_stdout(res.stdout), "NO_TOOLS_OK turns=1 tools=0 msgs=2")

    if "go" in results and "blood" in results:
        g, b = results["go"], results["blood"]
        _assert_eq("parity.req0.messages", normalize_messages(b.requests[0].body.get("messages") or []), normalize_messages(g.requests[0].body.get("messages") or []))
        _assert_eq("parity.final_text", normalize_stdout(b.stdout), normalize_stdout(g.stdout))

    summary = _summarize_results(results)
    literal_markdown = "# Status\n\n- **No tools**"

    def markdown_factory(turn_idx: int, body: dict[str, Any]) -> ScriptedTurn:
        return ScriptedTurn(kind="text", text=literal_markdown)

    output_modes = {}
    for mode in ("--text", "--porcelain"):
        mode_results = {}
        for client, binary in (("go", go_bin), ("blood", blood_bin)):
            if binary is None:
                continue
            res = run_client(
                client=client, binary=binary, spec=spec, turn_factory=markdown_factory, output_mode=mode,
            )
            mode_results[client] = res
            label = f"{client} {mode}"
            _assert_eq(f"{label} returncode", res.returncode, 0)
            _assert_eq(f"{label} stderr", res.stderr, "")
            _assert_eq(f"{label} http_requests", len(res.requests), 1)
            _assert_sse_requests(res)
            _assert_eq(f"{label} final_text", normalize_stdout(res.stdout), literal_markdown)
        output_modes[mode] = _summarize_results(mode_results)
    summary["output_modes"] = output_modes
    return summary


def scenario_max_turns_one_fails_without_second_http(
    go_bin: pathlib.Path | None,
    blood_bin: pathlib.Path | None,
) -> dict[str, Any]:
    """One-turn budget with a tool call executes Turn 1 and fails without a second HTTP call."""
    spec = InvocationSpec(
        shared_args=[
            "-p", f"ollama:{SYNTHETIC_MODEL_TAG}",
            "-m", "Tool budget test.",
            "--max-turns", "1",
            "--tools", "read_file",
            "Read sample.txt",
        ],
        stdin_text=None,
        work_files={"sample.txt": "only-line\n"},
        tools_enabled=True,
    )
    factory = _make_read_file_factory(
        call_id="call_budget_01",
        read_args={"path": "sample.txt"},
        answer_prefix="SHOULD_NOT_HAPPEN",
    )

    results: dict[str, RunResult] = {}
    for client, binary in (("go", go_bin), ("blood", blood_bin)):
        if binary is None:
            continue
        res = run_client(client=client, binary=binary, spec=spec, turn_factory=factory)
        results[client] = res
        _assert(res.returncode != 0, f"{client} expected nonzero exit for max_turns=1 tool call, got 0")
        _assert_eq(f"{client} stdout_empty", res.stdout, "")
        _assert(bool(res.stderr.strip()), f"{client} expected error diagnostic on stderr")
        _assert_eq(f"{client} http_requests", len(res.requests), 1)
        _assert_sse_requests(res)

    if "go" in results and "blood" in results:
        g, b = results["go"], results["blood"]
        _assert_eq("parity.req0.messages", normalize_messages(b.requests[0].body.get("messages") or []), normalize_messages(g.requests[0].body.get("messages") or []))

    return _summarize_results(results)


def scenario_missing_prompt_no_stdin_fails_without_http(
    go_bin: pathlib.Path | None,
    blood_bin: pathlib.Path | None,
) -> dict[str, Any]:
    """Missing prompt with /dev/null stdin fails with a diagnostic and makes zero HTTP calls."""
    spec = InvocationSpec(
        shared_args=["-p", f"ollama:{SYNTHETIC_MODEL_TAG}"],
        stdin_text=None,
        tools_enabled=False,
    )

    def factory(turn_idx: int, body: dict[str, Any]) -> ScriptedTurn:
        return ScriptedTurn(kind="text", text="UNEXPECTED_HTTP_CALL")

    results: dict[str, RunResult] = {}
    for client, binary in (("go", go_bin), ("blood", blood_bin)):
        if binary is None:
            continue
        res = run_client(client=client, binary=binary, spec=spec, turn_factory=factory)
        results[client] = res
        _assert(res.returncode != 0, f"{client} expected nonzero exit with no prompt/stdin, got 0")
        _assert_eq(f"{client} stdout_empty", res.stdout, "")
        _assert(bool(res.stderr.strip()), f"{client} expected diagnostic on stderr")
        _assert_eq(f"{client} http_requests", len(res.requests), 0)

    return _summarize_results(results)


def _summarize_results(results: dict[str, RunResult]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for client, res in results.items():
        summary[client] = {
            "returncode": res.returncode,
            "http_requests": len(res.requests),
            "envelopes": [r.envelope for r in res.requests],
            "final_text": normalize_stdout(res.stdout),
            "stderr_nonempty": bool(res.stderr.strip()),
        }
    return summary


# ---------------------------------------------------------------------------
# Binary discovery & optional private Blood build
# ---------------------------------------------------------------------------

def resolve_go_binary(explicit: str | None) -> tuple[pathlib.Path | None, str]:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    elif os.environ.get("TERM_LLM_GO_BIN"):
        candidates.append(os.environ["TERM_LLM_GO_BIN"])
    else:
        found = shutil.which("term-llm")
        if found:
            candidates.append(found)
        candidates.append("/usr/local/bin/term-llm")

    for cand in candidates:
        p = pathlib.Path(cand)
        if p.is_file() and os.access(p, os.X_OK):
            try:
                with tempfile.TemporaryDirectory(prefix="parity-go-version-") as td:
                    ver = subprocess.run(
                        [str(p), "--version"],
                        env=_clean_env(pathlib.Path(td)),
                        text=True,
                        capture_output=True,
                        timeout=5.0,
                        stdin=subprocess.DEVNULL,
                    )
                version_line = (ver.stdout.strip() or ver.stderr.strip() or "unknown").splitlines()[0]
            except Exception as exc:
                return None, f"Go binary {p} failed version probe: {exc}"
            return p, version_line
    return None, "prebuilt Go term-llm executable not found"


def build_blood_in_private_dir(
    ask_dir: pathlib.Path,
    sdk_path: pathlib.Path,
    build_dir: pathlib.Path,
) -> tuple[pathlib.Path | None, str]:
    src_dir = ask_dir / "src"
    if not (src_dir / "package.blood").is_file():
        return None, f"Blood package source not found under {src_dir}"
    if not (sdk_path.is_file() and os.access(sdk_path, os.X_OK)):
        return None, f"Blood SDK not executable at {sdk_path}"

    build_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = build_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    pkg_copy = build_dir / "src"
    if pkg_copy.exists():
        shutil.rmtree(pkg_copy)
    shutil.copytree(src_dir, pkg_copy)

    out_bin = build_dir / "blood-term"
    db_dir = build_dir / "db"
    env = dict(os.environ)
    env["TMPDIR"] = str(tmp_dir)
    env["BLOOD_DAEMON"] = "0"

    proc = subprocess.run(
        [str(sdk_path), "--db", str(db_dir), "--frozen", "build", "--opt", "0", "-o", str(out_bin)],
        cwd=str(pkg_copy),
        env=env,
        text=True,
        capture_output=True,
        timeout=180.0,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0 or not out_bin.is_file():
        detail = (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
        return None, f"Blood build failed in {build_dir}: {detail}"
    return out_bin, f"built in {build_dir}"


def probe_blood_ask_support(binary: pathlib.Path) -> tuple[bool, str]:
    """Verify the Blood binary supports the `ask` subcommand (`ask --help`)."""
    try:
        proc = subprocess.run(
            [str(binary), "ask", "--help"],
            text=True,
            capture_output=True,
            timeout=5.0,
            stdin=subprocess.DEVNULL,
        )
    except Exception as exc:
        return False, f"probe failed: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
        return False, f"`{binary} ask --help` exited {proc.returncode}: {detail}"
    return True, "ask subcommand ready"


def resolve_blood_binary(
    *,
    explicit: str | None,
    ask_dir: pathlib.Path,
    build_requested: bool,
    sdk_path: pathlib.Path,
    build_dir: pathlib.Path,
) -> tuple[pathlib.Path | None, str]:
    if explicit:
        p = pathlib.Path(explicit).resolve()
        if not (p.is_file() and os.access(p, os.X_OK)):
            return None, f"explicit --blood-bin not executable: {p}"
        return p, f"explicit binary {p}"

    env_bin = os.environ.get("BLOOD_TERM_BIN")
    if env_bin:
        p = pathlib.Path(env_bin)
        if p.is_file() and os.access(p, os.X_OK):
            return p, f"BLOOD_TERM_BIN={p}"

    local_bin = ask_dir / "term-llm"
    if local_bin.is_file() and os.access(local_bin, os.X_OK) and not build_requested:
        return local_bin, f"local binary {local_bin}"

    if build_requested or (ask_dir / "src" / "package.blood").is_file():
        return build_blood_in_private_dir(ask_dir, sdk_path, build_dir)

    return None, (
        "Blood `ask` executable not found (--blood-bin unset, ./blood-term absent, "
        "and src/package.blood not yet present)"
    )


SCENARIOS: list[tuple[str, Callable[[pathlib.Path | None, pathlib.Path | None], dict[str, Any]]]] = [
    ("prompt_stdin_system_and_read_file", scenario_prompt_stdin_system_and_read_file),
    ("file_mutation_changes_answer_and_pagination", scenario_file_mutation_changes_answer_and_pagination),
    ("no_tools_default_text_only", scenario_no_tools_default_text_only),
    ("max_turns_one_fails_without_second_http", scenario_max_turns_one_fails_without_second_http),
    ("missing_prompt_no_stdin_fails_without_http", scenario_missing_prompt_no_stdin_fails_without_http),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Go term-llm ask vs Blood blood-term ask local parity test suite.")
    parser.add_argument("--go-bin", help="Path to prebuilt Go term-llm executable.")
    parser.add_argument("--blood-bin", help="Path to Blood blood-term executable.")
    parser.add_argument("--build-blood", action="store_true", help="Build Blood binary from ./src in a private build dir.")
    parser.add_argument("--sdk", default=DEFAULT_SDK_PATH, help="Path to Blood SDK binary.")
    parser.add_argument("--build-dir", default=DEFAULT_CACHE_BUILD_DIR, help="Private temporary dir for --build-blood.")
    parser.add_argument("--go-only", action="store_true", help="Run Go independent control only (skip Blood).")
    parser.add_argument("--blood-only", action="store_true", help="Run Blood only (skip Go; never fakes Go).")
    parser.add_argument("--json-report", help="Write structured JSON parity report to this path.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print detailed per-scenario summaries.")
    args = parser.parse_args(argv)

    if args.go_only and args.blood_only:
        print("ERROR: --go-only and --blood-only are mutually exclusive.", file=sys.stderr)
        return 2

    ask_dir = pathlib.Path(__file__).resolve().parents[2]

    go_bin: pathlib.Path | None = None
    go_note = "skipped (--blood-only)"
    if not args.blood_only:
        go_bin, go_note = resolve_go_binary(args.go_bin)

    blood_bin: pathlib.Path | None = None
    blood_note = "skipped (--go-only)"
    if not args.go_only:
        blood_bin, blood_note = resolve_blood_binary(
            explicit=args.blood_bin,
            ask_dir=ask_dir,
            build_requested=args.build_blood,
            sdk_path=pathlib.Path(args.sdk),
            build_dir=pathlib.Path(args.build_dir),
        )
        if blood_bin is not None:
            ok, probe_note = probe_blood_ask_support(blood_bin)
            if not ok:
                blood_note = f"{blood_note} -> UNAVAILABLE for ask parity ({probe_note})"
                blood_bin = None
            else:
                blood_note = f"{blood_note} ({probe_note})"

    print(f"Go control : {go_bin or 'UNAVAILABLE'} [{go_note}]")
    print(f"Blood CLI  : {blood_bin or 'UNAVAILABLE'} [{blood_note}]")

    if go_bin is None and blood_bin is None:
        print("FAIL: neither Go control nor Blood executable is available.", file=sys.stderr)
        return 2

    report: dict[str, Any] = {
        "go": {"binary": str(go_bin) if go_bin else None, "note": go_note},
        "blood": {"binary": str(blood_bin) if blood_bin else None, "note": blood_note},
        "mode": (
            "full_parity"
            if (go_bin is not None and blood_bin is not None)
            else ("go_control_only" if go_bin is not None else "blood_only")
        ),
        "scenarios": {},
    }

    failures = 0
    for name, fn in SCENARIOS:
        try:
            details = fn(go_bin, blood_bin)
            report["scenarios"][name] = {"status": "PASS", "details": details}
            mode_tag = "PARITY" if (go_bin and blood_bin) else ("GO-CONTROL" if go_bin else "BLOOD-ONLY")
            print(f"[PASS:{mode_tag}] {name}")
            if args.verbose:
                print(json.dumps(details, indent=2, ensure_ascii=False))
        except Exception as exc:
            failures += 1
            report["scenarios"][name] = {"status": "FAIL", "error": str(exc)}
            print(f"[FAIL] {name}: {exc}", file=sys.stderr)

    if args.json_report:
        out_path = pathlib.Path(args.json_report)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if failures > 0:
        print(f"SUMMARY: {len(SCENARIOS) - failures}/{len(SCENARIOS)} passed, {failures} failed.", file=sys.stderr)
        return 1

    if not args.go_only and blood_bin is None:
        print(
            f"PARTIAL: {len(SCENARIOS)}/{len(SCENARIOS)} Go independent control checks passed, "
            "but Blood `ask` binary is unavailable for side-by-side parity.",
            file=sys.stderr,
        )
        return 2

    if not args.blood_only and go_bin is None:
        print(
            f"PARTIAL: {len(SCENARIOS)}/{len(SCENARIOS)} Blood checks passed, "
            "but real Go `term-llm` control binary is unavailable.",
            file=sys.stderr,
        )
        return 2

    print(f"SUMMARY: {len(SCENARIOS)}/{len(SCENARIOS)} passed ({report['mode']}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
