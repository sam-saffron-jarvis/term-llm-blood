#!/usr/bin/env python3
"""Standalone custom OpenCode Go Responses and Gemini executable journeys."""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

sys.dont_write_bytecode = True
from edit_fixture import EditPty
from opencode_fixture import OC, gcall, gem, rcall, resp
from test_custom_edit import BEFORE, EXPECTED_DIFF, PROPOSAL, REQUEST, TARGET
from web_chat_fixture import payload


WEB_TOKEN = "synthetic-web-token"


@contextmanager
def denied_external():
    """A separate loopback origin for public metadata and non-forwarding proxies."""
    seen = []

    class Deny(BaseHTTPRequestHandler):
        def deny(self):
            seen.append((self.command, self.path, bool(self.headers.get("Authorization"))))
            self.send_error(403)

        do_CONNECT = do_GET = do_POST = deny

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Deny) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen
        finally:
            server.shutdown()
            worker.join(timeout=3)


class Route:
    def __init__(self, fixture, prefix):
        self.f = fixture
        self.responses = prefix == "muse-spark"
        self.model = f"{prefix}-journey-{uuid4().hex[:12]}-Max"
        self.selector = f"opencode-go:{self.model}"
        self.endpoint = ("/v1/responses" if self.responses else
                         f"/v1/models/{self.model}:streamGenerateContent?alt=sse")
        self.answer, self.call = (resp, rcall) if self.responses else (gem, gcall)
        fixture.catalog = {"data": [{"id": self.model[:-4]}, {"id": self.model}]}
        fixture.config.write_text(f'''\
default_provider: opencode-go
provider_discovery: config
providers:
  opencode-go:
    type: opencode-go
    model: {self.model}
    allowed_models: [{self.model}]
    base_url: "{fixture.url}/v1"
    api_key: "{fixture.token}"
serve:
  auto_title: false
''', encoding="utf-8")
        fixture.config.chmod(0o600)

    def take(self, rounds=1):
        f = self.f
        seen = [(r["method"], r["path"]) for r in f.requests]
        assert seen == [("GET", "/v1/models")] + [("POST", self.endpoint)] * rounds, seen
        for r in f.requests:
            assert r["headers"].get("authorization") == f"Bearer {f.token}"
            assert r["headers"].get("x-opencode-client") == "term-llm"
        sid = f.posts[0]["headers"].get("x-opencode-session")
        assert sid and all(p["headers"].get("x-opencode-session") == sid for p in f.posts)
        bodies = []
        for post in f.posts:
            assert post["headers"].get("content-type", "").startswith("application/json")
            body = post["body"]
            if self.responses:
                assert body["model"] == self.model and body["stream"] is True
                assert body["store"] is False and body["include"] == ["reasoning.encrypted_content"]
                assert "reasoning" not in body  # literal live suffix, not an effort override
                assert "input" in body and "messages" not in body
            else:
                assert post["headers"].get("x-goog-api-key") == f.token
                assert "thinkingConfig" not in body.get("generationConfig", {})
                assert "contents" in body and "messages" not in body
            assert f.token not in json.dumps(body)
            bodies.append(body)
        assert not f.turns
        f.requests.clear()
        f.posts.clear()
        return bodies

    def text(self, body):
        """Ordered non-system conversation text, excluding tool items."""
        if self.responses:
            return [(i["role"], i["content"]) for i in body["input"]
                    if i["type"] == "message" and i["role"] in ("assistant", "user")]
        return [("assistant" if i["role"] == "model" else i["role"], part["text"])
                for i in body["contents"] for part in i["parts"] if "text" in part]

    def tools(self, body):
        if self.responses:
            return body.get("tools", [])
        return [d for tool in body.get("tools", []) for d in tool["functionDeclarations"]]


def check_ask(route):
    f = route.f
    args = {"path": "read-note.txt", "start_line": 2, "end_line": 2}
    path = f.root / args["path"]
    secret_line = f"Synthetic local line {uuid4().hex} café 雪"
    original = f"not requested\n{secret_line}\nalso not requested\n"
    path.write_text(original, encoding="utf-8")
    ident = "read"
    prompt, final = "Read line two of the fixture.", "The fixture read completed. 雪"
    f.turns = [route.call("read_file", args, ident), route.answer(final)]
    result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file", "-p", route.selector, prompt)
    assert (result.returncode, result.stdout) == (0, final + "\n\n"), result
    assert secret_line not in result.stdout + result.stderr and f.token not in result.stderr
    first, follow = route.take(2)
    assert route.text(first) == route.text(follow) == [("user", prompt)]
    for body in (first, follow):
        assert [tool["name"] for tool in route.tools(body)] == [
            "manage_workspace", "read_file",
        ], body
    assert secret_line not in json.dumps(first, ensure_ascii=False)
    if route.responses:
        call, output = follow["input"][-2:]
        assert call["type"] == "function_call" and call["call_id"] == ident
        assert call["name"] == "read_file" and json.loads(call["arguments"]) == args
        assert output == {"type": "function_call_output", "call_id": ident, "output": f"2: {secret_line}"}
    else:
        replay = [(item["role"], part) for item in follow["contents"] for part in item["parts"]
                  if "functionCall" in part or "functionResponse" in part]
        assert replay == [
            ("model", {"functionCall": {"name": "read_file", "id": ident, "args": args}}),
            ("user", {"functionResponse": {"name": "read_file", "id": ident,
                                          "response": {"output": f"2: {secret_line}"}}}),
        ], replay
    assert path.read_text(encoding="utf-8") == original


def check_exec(route):
    f = route.f
    command = "printf fixture > must-not-run"
    prompt = "Suggest a fixture marker command."
    f.turns = [route.call("suggest_commands", {"suggestions": [
        {"command": command, "explanation": "fixture preview only", "likelihood": 9},
    ]})]
    result = f.run("exec", "--print-only", "-n", "1", "-p", route.selector, prompt)
    assert (result.returncode, result.stdout) == (0, command + "\n"), result
    assert not (f.root / "must-not-run").exists()
    body, = route.take()
    assert [t["name"] for t in route.tools(body)] == ["suggest_commands"]
    if route.responses:
        assert body["tool_choice"] == {"type": "function", "name": "suggest_commands"}
    else:
        assert body["toolConfig"]["functionCallingConfig"] == {
            "mode": "ANY", "allowedFunctionNames": ["suggest_commands"],
        }


def check_edit(route):
    f = route.f
    target = f.root / TARGET
    target.write_text(BEFORE, encoding="utf-8")
    target.chmod(0o640)
    args = [f.binary, "edit", "--no-session", "-p", route.selector, "-f", TARGET, REQUEST]
    for decision in (b"n", b"y"):
        f.turns = [route.answer(PROPOSAL)]
        with target.open("rb") as original:
            cli = EditPty(args, f.root, f.env, 30, 100)
            try:
                for line in EXPECTED_DIFF.splitlines():
                    cli.expect(line)
                cli.expect("Apply? y/n")
                inode = os.fstat(original.fileno()).st_ino
                assert target.read_text(encoding="utf-8") == BEFORE and target.stat().st_ino == inode
                body, = route.take()
                assert not route.tools(body)
                user, = [text for role, text in route.text(body) if role == "user"]
                doc = json.loads(user)
                assert (doc["target"], doc["snapshot"], doc["request"]) == (TARGET, BEFORE, REQUEST)
                cli.send(decision)
                status, output = cli.finish()
            finally:
                cli.close()
            assert original.read() == BEFORE.encode(), "edit changed the original inode"
        assert f.token.encode() not in output
        if decision == b"n":
            assert status == 2 and target.read_text(encoding="utf-8") == BEFORE, output
            assert target.stat().st_ino == inode
        else:
            assert status == 0 and target.read_text(encoding="utf-8") == BEFORE.replace("draft", "reviewed"), output
            assert target.stat().st_ino != inode and target.stat().st_mode & 0o777 == 0o640


@contextmanager
def web(route):
    f = route.f
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    proc = subprocess.Popen([f.binary, "serve", "web", "--port", str(port), "-p", route.selector],
                            cwd=f.root, env=f.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            assert proc.poll() is None, "local Web process exited during startup"
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.02)
        else:
            raise AssertionError("local Web process did not listen")
        yield port
    finally:
        proc.terminate()
        try:
            _, error = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, error = proc.communicate(timeout=3)
        assert f.token.encode() not in error and WEB_TOKEN.encode() not in error


def post(port, doc, session=""):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {WEB_TOKEN}"}
    if session:
        headers["X-Term-LLM-Session-ID"] = session
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request("POST", "/ui/v1/responses", json.dumps(doc).encode(), headers)
        response = conn.getresponse()
        return response.status, response.headers.get("x-session-id"), response.read()


def check_web(route, port):
    f = route.f
    first, second = "Remember violet.", "Which color?"
    first_reply, second_reply = "I noted violet.", "Violet."
    session = previous = ""
    history = []
    for prompt, reply in ((first, first_reply), (second, second_reply)):
        request = dict(payload(prompt), model=route.model)
        if previous:
            request["previous_response_id"] = previous
            blocked = dict(request, model="blocked-by-provider-policy")
            assert post(port, blocked, session)[0] == 400
            assert not f.requests, "denied Web continuation reached inference"
        f.turns = [route.answer(reply)]
        status, sid, data = post(port, request, session)
        assert status == 200 and sid and (not session or sid == session), (status, data)
        assert f.token.encode() not in data and WEB_TOKEN.encode() not in data
        events = [json.loads(line[6:]) for line in data.splitlines() if line.startswith(b"data: {")]
        assert events[-1]["type"] == "response.completed", data
        completed = events[-1]["response"]
        assert completed["model"] == route.model and completed["id"] != previous
        assert "".join(e["delta"] for e in events if e["type"] == "response.output_text.delta") == reply
        history.append(("user", prompt))
        body, = route.take()
        assert not route.tools(body) and route.text(body) == history
        history.append(("assistant", reply))
        session, previous = sid, completed["id"]
        # The next turn still uses this process's active policy/config snapshot.
        if prompt == first:
            config = f.config.read_text(encoding="utf-8")
            f.config.write_text(config.replace("/v1", "/trap").replace(f"[{route.model}]", "[blocked]"),
                                encoding="utf-8")


def check(source):
    with denied_external() as (external, seen):
        for prefix in ("muse-spark", "gemini"):
            with OC(source) as f:
                f.env.update(PATH=str(f.binary.parent), TERM="xterm-256color",
                             TERM_LLM_SERVE_TOKEN=WEB_TOKEN, OPENCODE_CATALOG_BASE_URL=external)
                for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                    f.env[name] = f.env[name.lower()] = external
                assert list(f.binary.parent.iterdir()) == [f.binary]
                assert not f.binary.is_symlink() and not f.binary.samefile(source)
                route = Route(f, prefix)
                check_ask(route)
                check_exec(route)
                check_edit(route)
                with web(route) as port:
                    check_web(route, port)
                assert not seen, seen
                assert list(f.binary.parent.iterdir()) == [f.binary]
    print("OK: standalone OpenCode Go Responses and Gemini ask/replay, print-only exec, edit approval, and Web policy")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
