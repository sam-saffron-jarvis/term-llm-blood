"""Isolated loopback OpenCode Go fixture for the A12 CLI regressions."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading


_DISCOVERY = "/_proxy/client/v2/providers"
_MOUNT = "/fixture/oc"
_CHAT = "/chat/completions"
_MODELS = "/models"


def _chunk(delta, finish_reason=None):
    return {
        "id": "chatcmpl-a12-fixture",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def answer(text):
    return [_chunk({"role": "assistant", "content": text}), _chunk({}, "stop")]


def call(name, args, ident="c1", reasoning=""):
    return [
        _chunk({
            "role": "assistant",
            "reasoning_content": reasoning,
            "tool_calls": [{
                "index": 0,
                "id": ident,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }],
        }),
        _chunk({}, "tool_calls"),
    ]


def finished(output):
    return {"type": "response.completed", "response": {
        "id": "resp_oc", "object": "response", "status": "completed", "output": output,
        "usage": {"input_tokens": 17, "output_tokens": 3, "total_tokens": 20},
    }}


def resp(text):
    delta = {"type": "response.output_text.delta", "item_id": "msg_oc", "output_index": 0,
             "content_index": 0, "delta": text}
    message = {"type": "message", "role": "assistant", "id": "msg_oc", "status": "completed",
               "content": [{"type": "output_text", "text": text, "annotations": []}]}
    return [delta, finished([message])]


def rcall(name, args, ident="call_1"):
    return [finished([{"type": "function_call", "id": "fc_" + ident, "call_id": ident,
                       "name": name, "arguments": json.dumps(args), "status": "completed"}])]


def _messages(block, delta, reason):
    return [
        {"type": "message_start", "message": {"type": "message", "role": "assistant",
            "id": "msg_test", "content": [], "usage": {"input_tokens": 17, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]


def msg(text):
    return _messages({"type": "text", "text": ""}, {"type": "text_delta", "text": text}, "end_turn")


def mcall(name, args, ident="toolu_1"):
    return _messages({"type": "tool_use", "name": name, "id": ident, "input": {}},
                     {"type": "input_json_delta", "partial_json": json.dumps(args)}, "tool_use")


def gevent(parts, finish='STOP'):
    candidate = {'index': 0, 'content': {'role': 'model', 'parts': parts}}
    if finish:
        candidate['finishReason'] = finish
    return {'candidates': [candidate], 'usageMetadata': {
        'promptTokenCount': 17, 'candidatesTokenCount': 3, 'thoughtsTokenCount': 0, 'totalTokenCount': 20}}


def gem(text):
    return [gevent([{'text': text}])]


def gcall(name, args, ident='call_1', signature=''):
    fn = {'name': name, 'args': args}
    if ident:
        fn['id'] = ident
    part = {'functionCall': fn}
    if signature:
        part['thoughtSignature'] = signature
    return [gevent([part])]


class OC:
    def __init__(self, binary):
        self._source = Path(binary).absolute()
        self.token = "synthetic-a12-opencode-proxy-token"
        self.discovery_status = 200
        self.catalog_status = 200
        self.discovery = {
            "revision": 11,
            "providers": [{
                "id": "opencode-go",
                "family": "inference",
                "routes": [{
                    "name": "opencode-go",
                    "profile": "opencode-go",
                    "local_prefix": _MOUNT + "/",
                    "websocket": False,
                }],
            }],
        }
        self.metadata = {}
        self.catalog = {"data": [
            {"id": "deepseek-v4.1-flash"},
            {"id": "deepseek-v4-pro"},
        ]}
        self.turns = []
        self.requests = []
        self.posts = []
        self._lock = threading.Lock()

    def __enter__(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _record(self, body=None):
                record = {
                    "method": self.command,
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": body,
                }
                with fixture._lock:
                    fixture.requests.append(record)
                    if self.command == "POST":
                        fixture.posts.append(record)

            def _send(self, status, content_type, data):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, status, doc):
                self._send(status, "application/json", json.dumps(doc).encode("utf-8"))

            def _authorized(self):
                return self.headers.get("Authorization") == f"Bearer {fixture.token}"

            def do_GET(self):
                self._record()
                if self.path in (_DISCOVERY, _MOUNT + _MODELS) and not self._authorized():
                    self._json(401, {"error": "missing fixture proxy token"})
                elif self.path == "/api.json":
                    self._json(200, fixture.metadata)
                elif self.path == _DISCOVERY:
                    self._json(fixture.discovery_status, fixture.discovery)
                elif self.path in (_MOUNT + _MODELS, "/v1" + _MODELS):
                    self._json(fixture.catalog_status, fixture.catalog)
                else:
                    self._json(404, {"error": "unexpected fixture GET"})

            def do_POST(self):
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                except (ValueError, OverflowError):
                    body = None
                self._record(body)
                messages = self.path in (_MOUNT + "/messages/v1/messages", "/v1/messages")
                gemini = (self.path.startswith((_MOUNT + '/gemini/models/', '/v1/models/')) and
                          self.path.endswith(':streamGenerateContent?alt=sse'))
                if not messages and not gemini and self.path not in (_MOUNT + _CHAT, "/v1" + _CHAT, _MOUNT + "/responses", "/v1/responses"):
                    self._json(404, {"error": "unexpected fixture POST"})
                    return
                authorized = self.headers.get("x-api-key") == fixture.token if messages else self._authorized()
                if gemini:
                    authorized = authorized and self.headers.get('x-goog-api-key') == fixture.token
                if self.path.startswith(_MOUNT + "/") and not authorized:
                    self._json(401, {"error": "missing fixture proxy token"})
                    return
                if not isinstance(body, dict):
                    self._json(400, {"error": "expected a JSON object"})
                    return
                with fixture._lock:
                    turn = fixture.turns.pop(0) if fixture.turns else None
                if turn is None:
                    self._json(500, {"error": "no scripted fixture turn"})
                elif isinstance(turn, tuple):
                    self._send(*turn)
                else:
                    if messages:
                        data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in turn)
                        self._send(200, "text/event-stream", data.encode())
                        return
                    data = "".join(f"data: {json.dumps(event)}\n\n" for event in turn)
                    self._send(200, "text/event-stream", (data if gemini else data + "data: [DONE]\n\n").encode("utf-8"))

        with ExitStack() as stack:
            temp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="a12-oc-"))).absolute()
            self.root = temp / "work"
            self.root.mkdir()
            bin_dir = temp / "bin"
            bin_dir.mkdir()
            self.binary = bin_dir / "term-llm"
            shutil.copy2(self._source, self.binary)

            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            self.url = f"http://127.0.0.1:{server.server_port}"
            self.env = {
                "PATH": "/usr/bin:/bin",
                "TERM": "dumb",
                "NO_COLOR": "1",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            }
            for key, dirname in (
                ("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"),
                ("XDG_RUNTIME_DIR", "runtime"), ("TMPDIR", "tmp"),
            ):
                directory = temp / dirname
                directory.mkdir(mode=0o700)
                self.env[key] = str(directory)
            # Block external fallbacks without forwarding any traffic.
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                self.env[key] = self.env[key.lower()] = self.url
            self.env["NO_PROXY"] = self.env["no_proxy"] = "127.0.0.1,localhost,::1"

            self.config = Path(self.env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
            self.config.parent.mkdir()
            self.config.write_text(
                "default_provider: opencode-go\n"
                "providers:\n"
                "  opencode-go:\n"
                "    type: opencode-go\n"
                "    model: deepseek-v4.1-flash\n"
                f'    base_url: "{self.url}/blocked-direct"\n'
                "proxy:\n"
                f'  url: "{self.url}"\n'
                f'  token: "{self.token}"\n'
                "  providers: [opencode-go]\n",
                encoding="utf-8",
            )
            self.env["TERM_LLM_CONFIG"] = str(self.config)

            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            self._stack = stack.pop_all()
        return self

    def __exit__(self, *exc):
        self._stack.close()

    def run(self, *args):
        return subprocess.run(
            [str(self.binary), *args], cwd=self.root, env=self.env,
            stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20,
        )
