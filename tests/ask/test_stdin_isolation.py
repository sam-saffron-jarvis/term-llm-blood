#!/usr/bin/env python3
"""Check public ask stdin isolation: pass the path to the Blood CLI."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


QUESTION = "A38 fixture question"
ANSWER = "A38 fixture answer"
MARKER = b"a38_local_stdin_text"
STAGED = (MARKER + b"\n") * 64
NOTICE = re.compile(
    r'^\[User uploaded file: "stdin\.txt" \(MIME type: "text/plain", size: (\d+) bytes\)\. '
    r'Contents are not included in model context\. Saved local path: ("(?:[^"\\]|\\.)*")\. '
    r'Use available file or shell tools to inspect it\.\]\n\n'
)


def user_messages(request):
    return [m.get("content") for m in request.get("messages", []) if m.get("role") == "user"]


def live_stage(scratch, quoted_path):
    path = Path(json.loads(quoted_path))
    if not path.is_absolute() or not path.is_relative_to(scratch):
        return False
    parts = path.relative_to(scratch).parts
    if len(parts) != 2 or parts[0] == ".." or parts[1] != "stdin.txt":
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    directory = os.open(scratch / parts[0], flags | os.O_DIRECTORY)
    try:
        with os.fdopen(os.open(parts[1], flags, dir_fd=directory), "rb") as staged:
            info = os.fstat(staged.fileno())
            return (stat.S_ISREG(info.st_mode) and info.st_size == len(STAGED)
                    and staged.read(len(STAGED) + 1) == STAGED)
    finally:
        os.close(directory)


class Fixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def unexpected(self):
        self.server.requests.append(None)
        self.send_error(404)

    do_GET = do_HEAD = unexpected

    def do_POST(self):
        receipt = {}
        self.server.requests.append(receipt)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 65536:
                raise ValueError("unexpected request size")
            body = self.rfile.read(length)
            request = json.loads(body)
            if not isinstance(request, dict):
                raise ValueError("unexpected request format")
            leaked = MARKER in body or MARKER.decode() in json.dumps(request)
            receipt.update(request=request, leaked=leaked)
            users = user_messages(request)
            match = NOTICE.match(users[-1]) if users and isinstance(users[-1], str) else None
            if match:
                receipt["live_file"] = live_stage(self.server.scratch, match[2])
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            self.send_error(400)
            return
        stream = b"".join(
            b"data: " + json.dumps({"choices": [dict(index=0, delta=delta, finish_reason=reason)]}).encode()
            + b"\n\n"
            for delta, reason in (({"content": ANSWER}, None), ({}, "stop"))
        ) + b"data: [DONE]\n\n"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(stream)))
            self.end_headers()
            self.wfile.write(stream)
        except OSError:
            pass


def check(binary, root, server):
    dirs = {key: root / name for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"), ("XDG_STATE_HOME", "state"), ("TMPDIR", "tmp"),
    )}
    work = root / "work"
    for directory in (*dirs.values(), work):
        directory.mkdir(mode=0o700)
    server.scratch = dirs["TMPDIR"]
    config = dirs["XDG_CONFIG_HOME"] / "term-llm"
    config.mkdir(mode=0o700)
    (config / "config.yaml").write_text(
        "default_provider: fixture-local\nproviders:\n  fixture-local:\n"
        "    type: openai_compatible\n    model: fixture\n    api_key: fixture-only\n"
        f"    base_url: http://127.0.0.1:{server.server_port}/v1\n"
        "ask:\n  stdin_inline_max_bytes: 512\n  stdin_max_bytes: 4096\n",
        encoding="utf-8",
    )
    env = {key: str(value) for key, value in dirs.items()}
    env.update(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8", TERM="dumb", TERM_LLM_SKIP_UPDATE_CHECK="1")
    argv = [str(binary), "ask", "--no-session", "-p", "fixture-local:fixture", "--text", "--tools", "none"]

    def ask(payload, question=None):
        stdin = {"stdin": subprocess.DEVNULL} if payload is None else {"input": payload}
        return subprocess.run(argv + ([] if question is None else [question]), cwd=work, env=env,
                              capture_output=True, timeout=8, **stdin)

    for label, payload, diagnostic in (
        ("no pipe", None, b"question required (or use @agent with a default prompt)"),
        ("empty pipe", b"", b"question required (stdin was empty)"),
    ):
        run = ask(payload)
        assert run.returncode != 0 and diagnostic in run.stderr, f"{label}: wrong no-question behavior"
        assert not server.requests, f"{label}: unexpectedly reached provider"

    control = ask(b"", QUESTION)
    assert control.returncode == 0 and ANSWER.encode() in control.stdout, "empty pipe with question failed"
    assert len(server.requests) == 1 and server.requests[0], "empty pipe control did not issue one request"
    assert user_messages(server.requests[0]["request"]) == [QUESTION], "empty pipe altered the question"

    for label, trailer, diagnostic in (("NUL", b"\x00", b"nul"), ("invalid UTF-8", b"\xff", b"utf-8")):
        # Test both inline-eligible and staging-eligible input; neither may reach the model.
        for text in (MARKER, STAGED):
            run = ask(text + trailer, QUESTION)
            assert run.returncode != 0, f"{label}: unexpectedly accepted binary stdin"
            assert b"stdin" in run.stderr.lower() and diagnostic in run.stderr.lower(), f"{label}: wrong diagnostic"
            assert MARKER not in run.stdout + run.stderr, f"{label}: leaked stdin in CLI output"
            assert len(server.requests) == 1, f"{label}: unexpectedly reached provider"

    run = ask(STAGED, QUESTION)
    assert run.returncode == 0 and ANSWER.encode() in run.stdout, "staged ask with tools disabled failed"
    assert len(server.requests) == 2 and server.requests[-1], "staged ask did not issue exactly one request"
    receipt = server.requests[-1]
    request = receipt["request"]
    assert not receipt["leaked"], "staged stdin leaked on the wire"
    assert not request.get("tools") and not request.get("functions"), "staging exposed disabled tools"
    users = user_messages(request)
    assert len(users) == 1 and isinstance(users[0], str), "staging did not produce one text user message"
    match = NOTICE.match(users[0])
    assert match and int(match[1]) == len(STAGED), "missing or invalid staged stdin notice"
    assert users[0][match.end():] == QUESTION, "staging changed or framed the authored question"
    assert receipt.get("live_file"), "notice did not point to the live staged payload in private scratch"

    db = str(root / "fixture.db")
    with_session = [arg if arg != "--no-session" else f"--session-db={db}" for arg in argv]
    for extra, prompt in (([], QUESTION), (["--resume=#1"], "Synthetic follow-up")):
        turn = subprocess.run(with_session + extra + [prompt], env=env, cwd=work,
                              input=STAGED, capture_output=True, timeout=8)
        assert turn.returncode == 0 and ANSWER.encode() in turn.stdout, "session-backed staged ask failed"
        capture = server.requests[-1]
        assert capture.get("live_file") and not capture["leaked"], "session-backed input did not stage safely"
        users = user_messages(capture["request"])
        assert users[:-1] == ([QUESTION] if extra else []), "replay included staged material"
        notice = NOTICE.match(users[-1])
        assert notice and users[-1][notice.end():] == prompt, "session-backed prompt lost its framing"
        assert not any(server.scratch.iterdir()), "session-backed ask left a staged file"
    assert len(server.requests) == 4, "session-backed asks did not send exactly one request each"
    shown = subprocess.run([str(binary), "sessions", f"--session-db={db}", "show", "--json", "#1"],
                           env=env, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
    assert shown.returncode == 0, "could not read synthetic session"
    messages = json.loads(shown.stdout)["messages"]
    assert [msg["text_content"] for msg in messages] == [QUESTION, ANSWER, "Synthetic follow-up", ANSWER], (
        "saved dialogue contained staged material or lost visible text"
    )


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    binary = Path(sys.argv[1]).resolve(strict=True)
    with TemporaryDirectory(prefix="blood-a38-isolation-", dir="/tmp") as temporary:
        with HTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.requests = []
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                check(binary, Path(temporary).resolve(), server)
            finally:
                server.shutdown()
                thread.join()
    print("OK: ask distinguishes empty stdin, rejects binary stdin, and preserves tools none when staging")


if __name__ == "__main__":
    main()
