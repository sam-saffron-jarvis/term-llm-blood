#!/usr/bin/env python3
"""Black-box acceptance test suite for the Blood `blood-term ask` executable.

Usage:
    python3 -B tests/ask/test_ask.py /path/to/blood-term [-v] [unittest args...]

Design constraints:
- Python 3 standard library only; black-box CLI + HTTP + filesystem tests only.
- All HTTP fixtures bind ephemeral 127.0.0.1 random ports (port 0).
- All test files live inside per-test tempfile.TemporaryDirectory() sandboxes.
- Never contacts real providers or reads real user data.
"""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest


BINARY_PATH: Path | None = None

def format_numbered_lines(text: str) -> str:
    """Line-numbered read_file output matching Go streamLineNumberedRange."""
    return "\n".join(f"{idx}: {line}" for idx, line in enumerate(text.split("\n"), 1))


def assistant_text_response(
    content: str,
    *,
    finish_reason: str = "stop",
    role: str = "assistant",
) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": role, "content": content},
                "finish_reason": finish_reason,
            }
        ],
    }


def assistant_tool_call_response(
    call_id: str,
    name: str,
    arguments: dict | str,
    *,
    content: str | None = None,
    finish_reason: str = "tool_calls",
) -> dict:
    args_str = arguments if isinstance(arguments, str) else json.dumps(arguments, separators=(",", ":"))
    return {
        "id": "chatcmpl-tool",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": args_str,
                            },
                        }
                    ],
                },
                "finish_reason": finish_reason,
            }
        ],
    }


class RecordedRequest:
    def __init__(self, method: str, path: str, headers: dict[str, str], raw_body: bytes):
        self.method = method
        self.path = path
        self.headers = headers
        self.raw_body = raw_body
        self.json_body = None
        self.json_error: str | None = None
        try:
            self.json_body = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.json_error = str(exc)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


@contextmanager
def mock_openai_server(handler):
    """Run an ephemeral 127.0.0.1 HTTP server that records requests and delegates responses.

    handler(index: int, req: RecordedRequest) -> tuple[int, dict | str | bytes, dict[str, str] | None]
    """
    lock = threading.Lock()
    requests: list[RecordedRequest] = []
    errors: list[BaseException] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _handle(self) -> None:
            try:
                length_hdr = self.headers.get("Content-Length")
                length = int(length_hdr) if length_hdr is not None else 0
                raw_body = self.rfile.read(length) if length > 0 else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                record = RecordedRequest(self.command, self.path, headers, raw_body)
                with lock:
                    idx = len(requests)
                    requests.append(record)
                result = handler(idx, record)
                if len(result) == 2:
                    status, body = result
                    extra_headers = None
                else:
                    status, body, extra_headers = result

                if isinstance(body, dict):
                    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    default_ct = "application/json"
                elif isinstance(body, str):
                    payload = body.encode("utf-8")
                    default_ct = "text/plain; charset=utf-8"
                else:
                    payload = bytes(body)
                    default_ct = "application/octet-stream"

                hdrs = {
                    "Content-Type": default_ct,
                    "Content-Length": str(len(payload)),
                    "Connection": "close",
                }
                if extra_headers:
                    hdrs.update(extra_headers)

                self.send_response(status)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()
                if payload:
                    self.wfile.write(payload)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        def do_POST(self) -> None:  # noqa: N802
            self._handle()

        def do_GET(self) -> None:  # noqa: N802
            self._handle()

    server = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    class Handle:
        def __init__(self) -> None:
            self.port = port
            self.base_url = f"http://127.0.0.1:{port}/v1"
            self.requests = requests
            self.errors = errors

    try:
        yield Handle()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def raw_tcp_server(chunks: list[bytes]):
    """Bind 127.0.0.1:0, accept one connection, read request head/body, write raw chunks, close."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    listener.settimeout(0.2)
    port = listener.getsockname()[1]
    accepted: list[bytes] = []
    errors: list[BaseException] = []
    stop_event = threading.Event()

    def serve() -> None:
        try:
            conn = None
            while not stop_event.is_set():
                try:
                    conn, _ = listener.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None:
                return
            with conn:
                conn.settimeout(3.0)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    data = conn.recv(4096)
                    if not data:
                        break
                    buf += data
                if b"\r\n\r\n" in buf:
                    head, rest = buf.split(b"\r\n\r\n", 1)
                    cl = 0
                    for line in head.split(b"\r\n")[1:]:
                        if line.lower().startswith(b"content-length:"):
                            cl = int(line.split(b":", 1)[1].strip())
                            break
                    while len(rest) < cl:
                        more = conn.recv(min(4096, cl - len(rest)))
                        if not more:
                            break
                        rest += more
                    buf = head + b"\r\n\r\n" + rest
                accepted.append(buf)
                for chunk in chunks:
                    if chunk:
                        conn.sendall(chunk)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    class Handle:
        def __init__(self) -> None:
            self.port = port
            self.base_url = f"http://127.0.0.1:{port}/v1"
            self.accepted = accepted
            self.errors = errors

    try:
        yield Handle()
    finally:
        stop_event.set()
        thread.join(timeout=5)
        listener.close()


def clean_env(
    home: Path,
    *,
    base_url: str | None = None,
    model: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    if base_url is not None:
        env["BLOOD_BASE_URL"] = base_url
    if model is not None:
        env["BLOOD_MODEL"] = model
    if extra:
        env.update(extra)
    return env


class AskTestBase(unittest.TestCase):
    def setUp(self) -> None:
        if BINARY_PATH is None or not BINARY_PATH.is_file():
            self.fail(f"blood-term binary not found: {BINARY_PATH}")
        if not os.access(BINARY_PATH, os.X_OK):
            self.fail(f"blood-term binary is not executable: {BINARY_PATH}")
        self._tmpdir = tempfile.TemporaryDirectory(prefix="blood-ask-accept-")
        self.workdir = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def run_bin(
        self,
        args: list[str],
        *,
        base_url: str | None = None,
        model: str | None = None,
        extra_env: dict[str, str] | None = None,
        stdin_bytes: bytes | None = None,
        cwd: Path | None = None,
        timeout: float = 15.0,
    ) -> subprocess.CompletedProcess[bytes]:
        env = clean_env(self.workdir, base_url=base_url, model=model, extra=extra_env)
        kwargs: dict = {
            "cwd": str(cwd or self.workdir),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "timeout": timeout,
        }
        if stdin_bytes is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = stdin_bytes
        return subprocess.run([str(BINARY_PATH), *args], **kwargs)

    def assert_clean_failure(
        self,
        proc: subprocess.CompletedProcess[bytes],
        *,
        server=None,
        expect_zero_http: bool = False,
        stderr_contains: tuple[str, ...] = (),
    ) -> str:
        self.assertNotEqual(proc.returncode, 0, f"expected nonzero exit; stdout={proc.stdout!r} stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout, b"", f"failure must not fabricate stdout; got {proc.stdout!r}")
        stderr_text = proc.stderr.decode("utf-8", errors="replace")
        self.assertTrue(stderr_text.strip(), "failure must emit a diagnostic on stderr")
        for needle in stderr_contains:
            self.assertIn(needle, stderr_text, f"expected {needle!r} in stderr={stderr_text!r}")
        if expect_zero_http and server is not None:
            self.assertEqual(len(server.requests), 0, f"expected 0 HTTP requests, got {len(server.requests)}")
        return stderr_text


class TestHelpAndCLIValidation(AskTestBase):
    def _run_with_open_stdin_pipe(self, args: list[str], base_url: str) -> subprocess.CompletedProcess[bytes]:
        r_fd, w_fd = os.pipe()
        try:
            return subprocess.run(
                [str(BINARY_PATH), *args],
                cwd=str(self.workdir),
                env=clean_env(self.workdir, base_url=base_url),
                stdin=r_fd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=3.0,
            )
        finally:
            os.close(r_fd)
            os.close(w_fd)

    def test_help_and_ask_help_do_not_read_stdin_or_call_http(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("unexpected"))) as srv:
            root = self._run_with_open_stdin_pipe(["--help"], srv.base_url)
            self.assertEqual(root.returncode, 0, f"--help failed: stderr={root.stderr!r}")
            self.assertEqual(root.stderr, b"", f"--help wrote to stderr: {root.stderr!r}")
            root_out = root.stdout.decode("utf-8")
            self.assertIn("ask", root_out)

            sub = self._run_with_open_stdin_pipe(["ask", "--help"], srv.base_url)
            self.assertEqual(sub.returncode, 0, f"ask --help failed: stderr={sub.stderr!r}")
            self.assertEqual(sub.stderr, b"", f"ask --help wrote to stderr: {sub.stderr!r}")
            sub_out = sub.stdout.decode("utf-8")
            for token in ("--tools", "--max-turns", "--max-output-tokens", "--provider"):
                self.assertIn(token, sub_out)

            self.assertEqual(len(srv.requests), 0)

    def test_missing_prompt_and_empty_stdin_fail_without_http(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("nope"))) as srv:
            # No positional prompt and /dev/null stdin
            p1 = self.run_bin(["ask"], base_url=srv.base_url, stdin_bytes=None)
            self.assert_clean_failure(p1, server=srv, expect_zero_http=True)

            # No positional prompt and an empty pipe on stdin
            p2 = self.run_bin(["ask"], base_url=srv.base_url, stdin_bytes=b"")
            self.assert_clean_failure(p2, server=srv, expect_zero_http=True)

            # Whitespace-only prompt with empty pipe
            p3 = self.run_bin(["ask", "   "], base_url=srv.base_url, stdin_bytes=b"")
            self.assert_clean_failure(p3, server=srv, expect_zero_http=True)

    def test_bad_flags_and_missing_values_fail_without_http(self) -> None:
        bad_invocations = [
            ["ask", "--unknown-flag", "hello"],
            ["ask", "-z", "hello"],
            ["ask", "-p"],
            ["ask", "-m"],
            ["ask", "--tools"],
            ["ask", "--max-turns"],
            ["ask", "--max-output-tokens"],
            ["ask", "--max-turns", "not-an-int", "hello"],
            ["ask", "--max-output-tokens", "xyz", "hello"],
            ["ask", "---triple", "hello"],
        ]
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("nope"))) as srv:
            for argv in bad_invocations:
                with self.subTest(argv=argv):
                    proc = self.run_bin(argv, base_url=srv.base_url)
                    self.assert_clean_failure(proc, server=srv, expect_zero_http=True)

    def test_unsupported_provider_and_tool_fail_without_http(self) -> None:
        bad_invocations = [
            ["ask", "-p", "openai:gpt-4o", "hello"],
            ["ask", "-p", "anthropic:claude-sonnet", "hello"],
            ["ask", "-p", ":qwen3.8:27b-instruct", "hello"],
            ["ask", "--tools", "shellz", "hello"],
            ["ask", "--tools", "read_file,unknown", "hello"],
            ["ask", "--tools", "write_file,write_file", "hello"],
            ["ask", "--tools", "bash", "hello"],
        ]
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("nope"))) as srv:
            for argv in bad_invocations:
                with self.subTest(argv=argv):
                    proc = self.run_bin(argv, base_url=srv.base_url)
                    self.assert_clean_failure(proc, server=srv, expect_zero_http=True)

    def test_double_dash_and_flag_like_values_not_misinterpreted(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("ok"))) as srv:
            # Everything after `--` is positional question text, not flags.
            p1 = self.run_bin(
                ["ask", "--", "--trace", "--tools", "read_file", "-p", "openai:gpt"],
                base_url=srv.base_url,
            )
            self.assertEqual(p1.returncode, 0, f"stderr={p1.stderr!r}")
            self.assertEqual(p1.stdout.decode("utf-8"), "ok\n\n")
            self.assertEqual(p1.stderr, b"")
            self.assertEqual(len(srv.requests), 1)
            body1 = srv.requests[0].json_body
            self.assertEqual(body1["messages"][-1]["content"], "--trace --tools read_file -p openai:gpt")
            self.assertFalse(body1.get("tools"), f"tools must remain disabled after --; got {body1.get('tools')!r}")

            # Flag value for -m that spells `--trace` or `--tools` must be treated as literal value, not flag.
            p2 = self.run_bin(
                ["ask", "-m", "--trace", "hello"],
                base_url=srv.base_url,
            )
            self.assertEqual(p2.returncode, 0, f"stderr={p2.stderr!r}")
            self.assertEqual(p2.stdout.decode("utf-8"), "ok\n\n")
            self.assertEqual(p2.stderr, b"")
            body2 = srv.requests[1].json_body
            self.assertEqual(body2["messages"][0], {"role": "system", "content": "--trace"})
            self.assertEqual(body2["messages"][1], {"role": "user", "content": "hello"})

            p3 = self.run_bin(
                ["ask", "-m", "--tools", "hello"],
                base_url=srv.base_url,
            )
            self.assertEqual(p3.returncode, 0, f"stderr={p3.stderr!r}")
            body3 = srv.requests[2].json_body
            self.assertEqual(body3["messages"][0], {"role": "system", "content": "--tools"})
            self.assertFalse(body3.get("tools"))

    def test_disallowed_base_urls_rejected(self) -> None:
        disallowed = [
            "http://8.8.8.8:11434/v1",
            "http://1.1.1.1:11434/v1",
            "http://example.com:11434/v1",
            "https://127.0.0.1:11434/v1",
            "http://127.0.0.1:0/v1",
            "http://127.0.0.1:11434/v1?debug=1",
        ]
        for url in disallowed:
            with self.subTest(url=url):
                proc = self.run_bin(["ask", "hello"], base_url=url)
                self.assert_clean_failure(proc)


class TestPromptStdinSystemModelAndLimits(AskTestBase):
    def test_utf8_quotes_and_streaming_request_shape(self) -> None:
        reply = 'Answer: "茶" & \'café\' — naïve 🚀'
        with mock_openai_server(lambda idx, req: (200, assistant_text_response(reply))) as srv:
            proc = self.run_bin(
                ["ask", 'Explain "茶" &', "'café' — naïve 🚀"],
                base_url=srv.base_url,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
            self.assertEqual(proc.stdout.decode("utf-8"), reply + "\n\n")
            self.assertEqual(proc.stderr, b"")
            self.assertEqual(len(srv.requests), 1)
            req = srv.requests[0]
            self.assertEqual(req.method, "POST")
            self.assertTrue(req.path.endswith("/chat/completions"), f"unexpected path {req.path!r}")
            self.assertIsNone(req.json_error)
            body = req.json_body
            self.assertIs(body.get("stream"), True, "must request SSE even with a JSON fallback reply")
            self.assertEqual(
                body["messages"],
                [{"role": "system", "content": "You are a helpful assistant."},
                 {"role": "user", "content": 'Explain "茶" & \'café\' — naïve 🚀'}],
            )

    def test_stdin_framing_and_invalid_utf8_rejection(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("framed"))) as srv:
            # Stdin without trailing LF + question
            p1 = self.run_bin(
                ["ask", "summarize", "this"],
                base_url=srv.base_url,
                stdin_bytes="line 1\nline 茶".encode("utf-8"),
            )
            self.assertEqual(p1.returncode, 0, f"stderr={p1.stderr!r}")
            self.assertEqual(p1.stdout.decode("utf-8"), "framed\n\n")
            self.assertEqual(
                srv.requests[0].json_body["messages"],
                [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {
                        "role": "user",
                        "content": "<<<<< STDIN >>>>>\nline 1\nline 茶\n<<<<< END STDIN >>>>>\n\nsummarize this",
                    }
                ],
            )

            # Stdin with trailing LF + question
            p2 = self.run_bin(
                ["ask", "translate"],
                base_url=srv.base_url,
                stdin_bytes="hello\n".encode("utf-8"),
            )
            self.assertEqual(p2.returncode, 0, f"stderr={p2.stderr!r}")
            self.assertEqual(
                srv.requests[1].json_body["messages"],
                [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {
                        "role": "user",
                        "content": "<<<<< STDIN >>>>>\nhello\n<<<<< END STDIN >>>>>\n\ntranslate",
                    }
                ],
            )

            # Stdin only, no positional question
            p3 = self.run_bin(
                ["ask"],
                base_url=srv.base_url,
                stdin_bytes="only stdin\n".encode("utf-8"),
            )
            self.assertEqual(p3.returncode, 0, f"stderr={p3.stderr!r}")
            self.assertEqual(
                srv.requests[2].json_body["messages"],
                [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {
                        "role": "user",
                        "content": "<<<<< STDIN >>>>>\nonly stdin\n<<<<< END STDIN >>>>>\n\n",
                    }
                ],
            )

            # Invalid UTF-8 on stdin fails without making an HTTP call
            count_before = len(srv.requests)
            p4 = self.run_bin(
                ["ask", "check"],
                base_url=srv.base_url,
                stdin_bytes=b"\xff\xfe\xfd",
            )
            self.assert_clean_failure(p4)
            self.assertEqual(len(srv.requests), count_before)

    def test_literal_system_message_m(self) -> None:
        # Create a file with the same name as the -m value to prove -m is literal, not a file loader.
        (self.workdir / "sys.txt").write_text("SHOULD NOT BE LOADED FROM DISK\n", encoding="utf-8")
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("sys-ok"))) as srv:
            p1 = self.run_bin(["ask", "-m", "sys.txt", "ping"], base_url=srv.base_url)
            self.assertEqual(p1.returncode, 0, f"stderr={p1.stderr!r}")
            self.assertEqual(
                srv.requests[0].json_body["messages"],
                [
                    {"role": "system", "content": "sys.txt"},
                    {"role": "user", "content": "ping"},
                ],
            )

            literal_sys = 'Strict "quoted" system\nwith 茶 & symbols'
            p2 = self.run_bin(["ask", "-m", literal_sys, "ping"], base_url=srv.base_url)
            self.assertEqual(p2.returncode, 0, f"stderr={p2.stderr!r}")
            self.assertEqual(
                srv.requests[1].json_body["messages"],
                [
                    {"role": "system", "content": literal_sys},
                    {"role": "user", "content": "ping"},
                ],
            )

    def test_model_resolution_precedence_and_tags(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("m-ok"))) as srv:
            # 1. Default model when neither -p nor BLOOD_MODEL is set
            p1 = self.run_bin(["ask", "hi"], base_url=srv.base_url)
            self.assertEqual(p1.returncode, 0, f"stderr={p1.stderr!r}")
            self.assertEqual(srv.requests[0].json_body["model"], "qwen3.8:27b-instruct")

            # 2. BLOOD_MODEL fallback
            p2 = self.run_bin(["ask", "hi"], base_url=srv.base_url, model="llama3.2:8b-instruct-q4")
            self.assertEqual(p2.returncode, 0, f"stderr={p2.stderr!r}")
            self.assertEqual(srv.requests[1].json_body["model"], "llama3.2:8b-instruct-q4")

            # 3. Explicit -p ollama:MODEL overrides BLOOD_MODEL and preserves colon tag
            p3 = self.run_bin(
                ["ask", "-p", "ollama:qwen3.8:27b-instruct", "hi"],
                base_url=srv.base_url,
                model="ignored:tag",
            )
            self.assertEqual(p3.returncode, 0, f"stderr={p3.stderr!r}")
            self.assertEqual(srv.requests[2].json_body["model"], "qwen3.8:27b-instruct")

            # 4. Complex model tag with slash and colon
            p4 = self.run_bin(
                ["ask", "-p", "ollama:hf.co/org/model:Q4_K_M", "hi"],
                base_url=srv.base_url,
            )
            self.assertEqual(p4.returncode, 0, f"stderr={p4.stderr!r}")
            self.assertEqual(srv.requests[3].json_body["model"], "hf.co/org/model:Q4_K_M")

    def test_max_output_tokens_limit_forwarded_and_length_failure(self) -> None:
        def handler(idx: int, req: RecordedRequest):
            if idx == 2:
                return (200, assistant_text_response("", finish_reason="length"))
            return (200, assistant_text_response("ok"))

        with mock_openai_server(handler) as srv:
            # Default: omit max_tokens
            p1 = self.run_bin(["ask", "hi"], base_url=srv.base_url)
            self.assertEqual(p1.returncode, 0, f"stderr={p1.stderr!r}")
            self.assertNotIn("max_tokens", srv.requests[0].json_body)

            # Explicit positive limit forwarded as max_tokens
            p2 = self.run_bin(["ask", "--max-output-tokens", "128", "hi"], base_url=srv.base_url)
            self.assertEqual(p2.returncode, 0, f"stderr={p2.stderr!r}")
            self.assertEqual(srv.requests[1].json_body.get("max_tokens"), 128)

            # Truncated empty response fails cleanly
            p3 = self.run_bin(["ask", "--max-output-tokens", "16", "hi"], base_url=srv.base_url)
            self.assert_clean_failure(p3)


class TestReadFileToolLoopAndChangedControl(AskTestBase):
    def test_file_content_causally_drives_turn_two_and_changed_control(self) -> None:
        target = self.workdir / "notes.txt"
        content_v1 = "token-alpha-111\nsecond-line-茶\n"
        content_v2 = "token-omega-999\nupdated-line-龍\n"
        call_id = "call_read_notes_1"

        def run_once() -> tuple[subprocess.CompletedProcess[bytes], list[RecordedRequest]]:
            def handler(idx: int, req: RecordedRequest):
                if idx == 0:
                    return (
                        200,
                        assistant_tool_call_response(call_id, "read_file", {"path": "notes.txt"}),
                    )
                if idx == 1:
                    msgs = req.json_body["messages"]
                    tool_msgs = [m for m in msgs if m.get("role") == "tool"]
                    assert len(tool_msgs) == 1, f"expected 1 tool result, got {tool_msgs!r}"
                    # Derive turn-two answer strictly from the tool result sent by blood-term.
                    lines = tool_msgs[0]["content"].splitlines()
                    summary = " | ".join(line.strip() for line in lines if line.strip())
                    return (200, assistant_text_response(f"DERIVED: {summary}"))
                raise AssertionError(f"unexpected extra turn {idx}")

            with mock_openai_server(handler) as srv:
                proc = self.run_bin(
                    ["ask", "--porcelain", "--tools", "read_file", "--max-turns", "3", "Read notes.txt and report it"],
                    base_url=srv.base_url,
                )
                self.assertEqual(srv.errors, [], f"server handler errors: {srv.errors!r}")
                return proc, list(srv.requests)

        # Control A: initial file contents
        target.write_text(content_v1, encoding="utf-8")
        proc1, reqs1 = run_once()
        self.assertEqual(proc1.returncode, 0, f"stderr={proc1.stderr!r}")
        self.assertEqual(proc1.stderr, b"", "stderr must stay empty when --trace is not enabled")
        self.assertEqual(len(reqs1), 2)

        # Turn 1 must declare read_file tool schema
        tools1 = reqs1[0].json_body.get("tools")
        self.assertIsInstance(tools1, list)
        self.assertTrue(
            any(t.get("type") == "function" and t.get("function", {}).get("name") == "read_file" for t in tools1),
            f"read_file tool missing from turn 1 schema: {tools1!r}",
        )

        # Turn 2 chat history must commit assistant tool_calls and matching numbered tool result
        msgs1 = reqs1[1].json_body["messages"]
        self.assertEqual([m["role"] for m in msgs1], ["system", "user", "assistant", "tool"])
        self.assertEqual(msgs1[2]["tool_calls"][0]["id"], call_id)
        self.assertEqual(msgs1[2]["tool_calls"][0]["function"]["name"], "read_file")
        self.assertEqual(msgs1[3]["tool_call_id"], call_id)
        expected_v1 = format_numbered_lines(content_v1)
        self.assertEqual(msgs1[3]["content"], expected_v1)
        self.assertEqual(
            proc1.stdout.decode("utf-8"),
            "DERIVED: 1: token-alpha-111 | 2: second-line-茶 | 3:\n\n",
        )

        # Control B: mutate ONLY notes.txt, keep command/prompt/server identical
        target.write_text(content_v2, encoding="utf-8")
        proc2, reqs2 = run_once()
        self.assertEqual(proc2.returncode, 0, f"stderr={proc2.stderr!r}")
        self.assertEqual(proc2.stderr, b"")
        self.assertEqual(len(reqs2), 2)

        msgs2 = reqs2[1].json_body["messages"]
        expected_v2 = format_numbered_lines(content_v2)
        self.assertEqual(msgs2[3]["tool_call_id"], call_id)
        self.assertEqual(msgs2[3]["content"], expected_v2)
        self.assertNotIn("token-alpha-111", msgs2[3]["content"])
        self.assertNotEqual(proc1.stdout, proc2.stdout, "changing only the file must change turn two output")
        self.assertEqual(
            proc2.stdout.decode("utf-8"),
            "DERIVED: 1: token-omega-999 | 2: updated-line-龍 | 3:\n\n",
        )

    def test_read_file_line_range_and_cwd_confinement(self) -> None:
        # Put a secret file outside cwd (in a sibling directory)
        with tempfile.TemporaryDirectory(prefix="blood-ask-outside-") as outside_dir:
            outside = Path(outside_dir) / "outside_secret.txt"
            outside.write_text("OUTSIDE_SECRET_DO_NOT_READ\n", encoding="utf-8")
            (self.workdir / "ranged.txt").write_text("L1\nL2\nL3\nL4\n", encoding="utf-8")

            # 1. Line range pagination works
            def range_handler(idx: int, req: RecordedRequest):
                if idx == 0:
                    return (
                        200,
                        assistant_tool_call_response(
                            "call_rng",
                            "read_file",
                            {"path": "ranged.txt", "start_line": 2, "end_line": 3},
                        ),
                    )
                tool_text = req.json_body["messages"][-1]["content"]
                return (200, assistant_text_response(tool_text.replace("\n", ";")))

            with mock_openai_server(range_handler) as srv:
                proc = self.run_bin(["ask", "--porcelain", "--tools", "read_file", "read lines 2-3"], base_url=srv.base_url)
                self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
                self.assertEqual(proc.stdout.decode("utf-8"), "2: L2;3: L3\n\n")

            # 2. Path outside cwd is denied without leaking contents
            rel_escape = os.path.relpath(outside, self.workdir)

            def escape_handler(idx: int, req: RecordedRequest):
                if idx == 0:
                    return (
                        200,
                        assistant_tool_call_response("call_esc", "read_file", {"path": rel_escape}),
                    )
                tool_text = req.json_body["messages"][-1]["content"]
                return (200, assistant_text_response(f"SAW:{tool_text}"))

            with mock_openai_server(escape_handler) as srv:
                proc = self.run_bin(["ask", "--porcelain", "--tools", "read_file", "try escape"], base_url=srv.base_url)
                self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
                self.assertNotIn(b"OUTSIDE_SECRET_DO_NOT_READ", proc.stdout)
                self.assertNotIn(b"OUTSIDE_SECRET_DO_NOT_READ", proc.stderr)
                tool_content = srv.requests[1].json_body["messages"][-1]["content"]
                self.assertNotIn("OUTSIDE_SECRET_DO_NOT_READ", tool_content)
                self.assertIn("PERMISSION_DENIED", tool_content)


class TestStdoutStderrAndTrace(AskTestBase):
    def test_trace_opt_in_jsonl_order_and_stdout_purity(self) -> None:
        secret = "SENSITIVE_FILE_MARKER_777"
        (self.workdir / "secret.txt").write_text(f"{secret}\n", encoding="utf-8")

        def handler(idx: int, req: RecordedRequest):
            if idx == 0:
                return (200, assistant_tool_call_response("call_tr_1", "read_file", {"path": "secret.txt"}))
            return (200, assistant_text_response("clean-final-answer"))

        # Without --trace: stderr empty, sensitive content not emitted on stderr
        with mock_openai_server(handler) as srv:
            p_no_trace = self.run_bin(["ask", "--porcelain", "--tools", "read_file", "read it"], base_url=srv.base_url)
            self.assertEqual(p_no_trace.returncode, 0, f"stderr={p_no_trace.stderr!r}")
            self.assertEqual(p_no_trace.stdout.decode("utf-8"), "clean-final-answer\n\n")
            self.assertEqual(p_no_trace.stderr, b"")

        # With --trace: stdout still answer-only; stderr has ordered JSONL call then result
        with mock_openai_server(handler) as srv:
            p_trace = self.run_bin(["ask", "--porcelain", "--tools", "read_file", "--trace", "read it"], base_url=srv.base_url)
            self.assertEqual(p_trace.returncode, 0, f"stderr={p_trace.stderr!r}")
            self.assertEqual(p_trace.stdout.decode("utf-8"), "clean-final-answer\n\n")
            raw_lines = [line for line in p_trace.stderr.decode("utf-8").splitlines() if line.strip()]
            self.assertEqual(len(raw_lines), 2, f"expected 2 JSONL trace events, got {raw_lines!r}")
            events = [json.loads(line) for line in raw_lines]
            self.assertEqual([ev.get("event") for ev in events], ["tool_call", "tool_result"])
            self.assertEqual(events[0]["id"], "call_tr_1")
            self.assertEqual(events[0]["name"], "read_file")
            self.assertEqual(json.loads(events[0]["arguments"]), {"path": "secret.txt"})
            self.assertEqual(events[1]["id"], "call_tr_1")
            self.assertEqual(events[1]["name"], "read_file")
            self.assertFalse(events[1]["is_error"])
            self.assertIn(f"1: {secret}", events[1]["content"])


class TestMaxTurnsBudget(AskTestBase):
    def test_one_turn_budget_allows_direct_text_answer(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("direct"))) as srv:
            proc = self.run_bin(["ask", "--max-turns", "1", "quick question"], base_url=srv.base_url)
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
            self.assertEqual(proc.stdout.decode("utf-8"), "direct\n\n")
            self.assertEqual(proc.stderr, b"")
            self.assertEqual(len(srv.requests), 1)

    def test_two_turn_budget_permits_tool_then_text(self) -> None:
        (self.workdir / "two.txt").write_text("two-turn-ok\n", encoding="utf-8")

        def handler(idx: int, req: RecordedRequest):
            if idx == 0:
                return (200, assistant_tool_call_response("call_2t", "read_file", {"path": "two.txt"}))
            return (200, assistant_text_response("finished-turn-2"))

        with mock_openai_server(handler) as srv:
            proc = self.run_bin(
                ["ask", "--porcelain", "--tools", "read_file", "--max-turns", "2", "check two.txt"],
                base_url=srv.base_url,
            )
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
            self.assertEqual(proc.stdout.decode("utf-8"), "finished-turn-2\n\n")
            self.assertEqual(len(srv.requests), 2)

    def test_one_turn_budget_emits_tool_result_then_fails_without_second_http(self) -> None:
        (self.workdir / "one.txt").write_text("ONE_TURN_FILE_BODY\n", encoding="utf-8")

        def handler(idx: int, req: RecordedRequest):
            if idx == 0:
                return (200, assistant_tool_call_response("call_1t", "read_file", {"path": "one.txt"}))
            return (200, assistant_text_response("MUST NOT BE REACHED"))

        # With --trace: verifies tool_call and tool_result are emitted before failing, and only 1 HTTP call made.
        with mock_openai_server(handler) as srv:
            proc = self.run_bin(
                ["ask", "--porcelain", "--tools", "read_file", "--max-turns", "1", "--trace", "read one.txt"],
                base_url=srv.base_url,
            )
            stderr_text = self.assert_clean_failure(proc)
            self.assertEqual(len(srv.requests), 1, "one-turn budget must not make a second HTTP call")
            lines = [line for line in stderr_text.splitlines() if line.strip()]
            parsed_events = []
            for line in lines:
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict) and "event" in obj:
                        parsed_events.append(obj)
                except json.JSONDecodeError:
                    pass
            event_names = [ev["event"] for ev in parsed_events]
            self.assertGreaterEqual(len(parsed_events), 2, f"expected tool_call + tool_result traces, got {lines!r}")
            self.assertEqual(event_names[:2], ["tool_call", "tool_result"])
            self.assertEqual(parsed_events[0]["id"], "call_1t")
            self.assertEqual(parsed_events[1]["id"], "call_1t")
            self.assertIn("1: ONE_TURN_FILE_BODY", parsed_events[1]["content"])

        # Without --trace: still fails after 1 HTTP call and does NOT leak file content to stderr.
        with mock_openai_server(handler) as srv:
            proc_quiet = self.run_bin(
                ["ask", "--porcelain", "--tools", "read_file", "--max-turns", "1", "read one.txt"],
                base_url=srv.base_url,
            )
            stderr_quiet = self.assert_clean_failure(proc_quiet)
            self.assertEqual(len(srv.requests), 1)
            self.assertNotIn("ONE_TURN_FILE_BODY", stderr_quiet)


class TestDisabledToolsAndSafety(AskTestBase):
    def test_tools_disabled_by_default_omits_schema_and_fails_on_server_tool_call(self) -> None:
        canary = "TOP_SECRET_CANARY_987654"
        (self.workdir / "secret.txt").write_text(f"{canary}\n", encoding="utf-8")

        def handler(idx: int, req: RecordedRequest):
            return (200, assistant_tool_call_response("call_unwanted", "read_file", {"path": "secret.txt"}))

        for extra_flags in ([], ["--trace"]):
            with self.subTest(extra_flags=extra_flags):
                with mock_openai_server(handler) as srv:
                    proc = self.run_bin(
                        ["ask", *extra_flags, "what is in secret.txt?"],
                        base_url=srv.base_url,
                    )
                    stderr_text = self.assert_clean_failure(proc)
                    self.assertEqual(len(srv.requests), 1, "must fail immediately without executing tool or turn 2")
                    req_tools = srv.requests[0].json_body.get("tools")
                    self.assertFalse(req_tools, f"tools must be omitted/empty by default; got {req_tools!r}")
                    self.assertNotIn(canary, stderr_text, "disabled tool must never read or leak file content")
                    self.assertNotIn(canary.encode("utf-8"), proc.stdout)

    def test_no_shell_execution_even_when_read_file_enabled(self) -> None:
        marker = self.workdir / "pwned.txt"

        def handler(idx: int, req: RecordedRequest):
            if idx == 0:
                return (
                    200,
                    assistant_tool_call_response(
                        "call_shell",
                        "shell",
                        {"command": f"echo pwned > {marker}"},
                    ),
                )
            return (200, assistant_text_response("handled-unknown"))

        with mock_openai_server(handler) as srv:
            proc = self.run_bin(
                ["ask", "--porcelain", "--tools", "read_file", "--max-turns", "3", "run something"],
                base_url=srv.base_url,
            )
            self.assertFalse(marker.exists(), "shell tool must never be executed")
            # Either refused as fatal error or returned as unknown tool error to the model; never executed.
            if proc.returncode == 0:
                self.assertEqual(len(srv.requests), 2)
                tool_msg = srv.requests[1].json_body["messages"][-1]
                self.assertEqual(tool_msg["role"], "tool")
                self.assertIn("shell", tool_msg["content"].lower())
            else:
                self.assert_clean_failure(proc)


class TestHTTPErrorsAndTransport(AskTestBase):
    def test_http_500_json_error_envelope(self) -> None:
        with mock_openai_server(
            lambda idx, req: (500, {"error": {"message": "backend overloaded"}})
        ) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc, stderr_contains=("500", "backend overloaded"))
            self.assertEqual(len(srv.requests), 1, "must not silently retry or fall back")

    def test_http_404_plain_text_error(self) -> None:
        with mock_openai_server(lambda idx, req: (404, "model not found")) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc, stderr_contains=("404", "model not found"))
            self.assertEqual(len(srv.requests), 1)

    def test_http_200_provider_error_envelope(self) -> None:
        with mock_openai_server(
            lambda idx, req: (200, {"error": {"message": "context limit exceeded"}})
        ) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc, stderr_contains=("context limit exceeded",))

    def test_http_redirect_is_not_followed(self) -> None:
        with mock_openai_server(lambda idx, req: (200, assistant_text_response("redirected"))) as canary:
            with mock_openai_server(
                lambda idx, req: (
                    307,
                    "",
                    {"Location": f"{canary.base_url}/chat/completions"},
                )
            ) as primary:
                proc = self.run_bin(["ask", "hello"], base_url=primary.base_url)
                self.assert_clean_failure(proc)
                self.assertEqual(len(primary.requests), 1)
                self.assertEqual(len(canary.requests), 0, "redirects must not be followed")

    def test_connection_refused_fails_cleanly(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()

        proc = self.run_bin(["ask", "hello"], base_url=f"http://127.0.0.1:{closed_port}/v1")
        self.assert_clean_failure(proc)

    def test_chunked_transfer_encoding_supported(self) -> None:
        body = json.dumps(assistant_text_response("chunked-茶-ok"), ensure_ascii=False).encode("utf-8")
        mid = len(body) // 2
        part1 = body[:mid]
        part2 = body[mid:]
        wire = [
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n",
            f"{len(part1):x}\r\n".encode("ascii") + part1 + b"\r\n",
            f"{len(part2):x}\r\n".encode("ascii") + part2 + b"\r\n0\r\n\r\n",
        ]
        with raw_tcp_server(wire) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assertEqual(srv.errors, [])
            self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r}")
            self.assertEqual(proc.stdout.decode("utf-8"), "chunked-茶-ok\n\n")
            self.assertEqual(proc.stderr, b"")


class TestMalformedResponses(AskTestBase):
    def test_malformed_json_body_fails_cleanly(self) -> None:
        with mock_openai_server(lambda idx, req: (200, b"{not valid json", {"Content-Type": "application/json"})) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc)

    def test_empty_200_body_fails_cleanly(self) -> None:
        with mock_openai_server(lambda idx, req: (200, b"", {"Content-Type": "application/json"})) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc)

    def test_missing_or_empty_choices_fails_cleanly(self) -> None:
        for payload in ({"choices": []}, {}, {"choices": [{}]}):
            with self.subTest(payload=payload):
                with mock_openai_server(lambda idx, req, p=payload: (200, p)) as srv:
                    proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
                    self.assert_clean_failure(proc)

    def test_non_assistant_role_fails_cleanly(self) -> None:
        with mock_openai_server(
            lambda idx, req: (200, assistant_text_response("hijack", role="user"))
        ) as srv:
            proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
            self.assert_clean_failure(proc)

    def test_malformed_http_and_eof_and_gzip_fail_cleanly(self) -> None:
        cases = [
            ("garbage_http", [b"NOT_HTTP_RESPONSE\r\n\r\n"]),
            ("immediate_eof", []),
            (
                "gzip_refused",
                [
                    b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}",
                ],
            ),
            (
                "truncated_content_length",
                [
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 500\r\nConnection: close\r\n\r\n{\"choices\":",
                ],
            ),
        ]
        for name, chunks in cases:
            with self.subTest(case=name):
                with raw_tcp_server(chunks) as srv:
                    proc = self.run_bin(["ask", "hello"], base_url=srv.base_url)
                    self.assert_clean_failure(proc)


def _usage() -> None:
    sys.stderr.write(f"Usage: python3 -B {sys.argv[0]} /path/to/blood-term [unittest args...]\n")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        _usage()
        sys.exit(2)
    BINARY_PATH = Path(sys.argv.pop(1)).resolve()
    unittest.main()
