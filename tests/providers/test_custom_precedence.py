#!/usr/bin/env python3
"""Provider selection precedence and policy gates in the Blood CLI.

Run: python3 -B tests/providers/test_custom_precedence.py /absolute/path/to/term-llm

All provider roots, models and credentials are synthetic. Only explicit
loopback ThreadingHTTPServer fixtures are contacted, with a temporary HOME,
XDG directories, working directory and no inherited configuration or proxy
environment.
"""

from __future__ import annotations

import http.server
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


PROMPT = "hello"
FIRST_REPLY = "A11-FIRST-REPLY"
SECOND_REPLY = "A11-SECOND-REPLY"
FALLBACK_REPLY = "A11-FALLBACK-REPLY"

ALPHA_KEY = "fixture-a11-alpha-key"
BETA_KEY = "fixture-a11-beta-key"
DISABLED_KEY = "fixture-a11-disabled-key"
BLOCKED_KEY = "fixture-a11-blocked-key"
FALLBACK_KEY = "fixture-a11-fallback-key"
SECRETS = (ALPHA_KEY, BETA_KEY, DISABLED_KEY, BLOCKED_KEY, FALLBACK_KEY)

DISABLED_ERROR = rb"disabled|enabled|unavailable|not available"
ALLOWED_ERROR = rb"allowed_models|allowed|permit|exclude|denied|policy|ceiling"


def sse_body(reply: str) -> bytes:
    events = [
        {
            "id": "chatcmpl-a11",
            "object": "chat.completion.chunk",
            "model": "fixture",
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": reply},
                "finish_reason": None,
            }],
        },
        {
            "id": "chatcmpl-a11",
            "object": "chat.completion.chunk",
            "model": "fixture",
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
    ]
    text = "".join(
        f"data: {json.dumps(event, separators=(',', ':'))}\n\n" for event in events
    )
    return (text + "data: [DONE]\n\n").encode("utf-8")


class Loopback:
    """Record every HTTP request made to one synthetic provider root."""

    def __init__(self, prefix: str, reply: str):
        self.prefix = prefix
        self.reply = reply
        self.expected_path = prefix + "/chat/completions"
        self.requests = []
        self.lock = threading.Lock()
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                return

            def _record(self):
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length > 0 else b""
                headers = {
                    key.lower(): value for key, value in self.headers.items()
                }
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    body = None
                record = {
                    "method": self.command,
                    "path": self.path,
                    "headers": headers,
                    "raw_body": raw,
                    "json": body,
                }
                with owner.lock:
                    owner.requests.append(record)
                return record

            def _send(self, status, payload, content_type):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

            def do_POST(self):
                record = self._record()
                if (self.path != owner.expected_path or
                        not isinstance(record["json"], dict)):
                    self._send(
                        404,
                        b'{"error":{"message":"unexpected fixture request"}}',
                        "application/json",
                    )
                    return
                self._send(200, sse_body(owner.reply), "text/event-stream")

            def do_GET(self):
                self._record()
                self._send(
                    404,
                    b'{"error":{"message":"unexpected fixture request"}}',
                    "application/json",
                )

        class Server(http.server.ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

    @property
    def root(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.prefix}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def provider_yaml(name, root, key, model, *, models=None, allowed=None,
                  enabled=None):
    lines = [
        f"  {name}:",
        "    type: openai_compatible",
        f"    model: {model}",
        f"    base_url: {root}",
        f"    api_key: {key}",
    ]
    if enabled is not None:
        lines.append(f"    enabled: {'true' if enabled else 'false'}")
    if models:
        lines.append("    models:")
        lines.extend(f"      - {model_id}" for model_id in models)
    if allowed:
        lines.append("    allowed_models:")
        lines.extend(f"      - {model_id}" for model_id in allowed)
    return "\n".join(lines) + "\n"


def config_yaml(default_provider, providers, *, ask_provider=None,
                ask_model=None):
    text = f"default_provider: {default_provider}\nproviders:\n"
    text += "".join(providers)
    if ask_provider or ask_model:
        text += "ask:\n"
        if ask_provider:
            text += f"  provider: {ask_provider}\n"
        if ask_model:
            text += f"  model: {ask_model}\n"
    return text


class Checker:
    def __init__(self, binary: Path, root: Path, first: Loopback,
                 second: Loopback, fallback: Loopback):
        self.binary = binary
        self.root = root
        self.first = first
        self.second = second
        self.fallback = fallback
        self.home = root / "home"
        self.config_home = root / "config"
        self.cwd = root / "work"
        for directory in (
            self.home, self.config_home, self.cwd,
            root / "data", root / "state", root / "cache", root / "tmp",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config_home),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "TMPDIR": str(root / "tmp"),
            "PATH": "/usr/bin:/bin",
            "TERM": "xterm-256color",
            "LC_ALL": "C.UTF-8",
            "NO_COLOR": "1",
            "SHELL": "/bin/sh",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def write_config(self, name: str, text: str) -> Path:
        path = (self.root / name).resolve()
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def invoke(self, explicit_config=None, selector=None, *, attached=False):
        argv = [str(self.binary)]
        if explicit_config is not None:
            if attached:
                argv.append(f"--config={explicit_config}")
            else:
                argv.extend(["--config", str(explicit_config)])
        argv.extend(["ask", "--no-session", "--text", "--no-spinner"])
        if selector is not None:
            argv.extend(["-p", selector])
        argv.append(PROMPT)
        return subprocess.run(
            argv,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )

    def traffic(self):
        return (
            len(self.first.requests),
            len(self.second.requests),
            len(self.fallback.requests),
        )

    def assert_no_secrets(self, proc, label: str):
        output = proc.stdout + proc.stderr
        for secret in SECRETS:
            assert secret.encode("utf-8") not in output, (
                label, "fixture credential leaked to output",
            )

    def success(self, label, server: Loopback, expected_path: str,
                expected_model: str, expected_key: str, reply: str, *,
                config=None, attached=False, selector=None):
        before = self.traffic()
        proc = self.invoke(config, selector, attached=attached)
        self.assert_no_secrets(proc, label)
        assert proc.returncode == 0, (
            label, proc.returncode, proc.stdout, proc.stderr,
        )
        assert proc.stderr == b"", (label, proc.stderr)
        output = proc.stdout.decode("utf-8")
        assert output.strip() == reply, (label, output, reply)
        for other in (FIRST_REPLY, SECOND_REPLY, FALLBACK_REPLY):
            if other != reply:
                assert other not in output, (
                    label, "unexpected provider reply marker", other,
                )

        servers = (self.first, self.second, self.fallback)
        expected_counts = list(before)
        expected_counts[servers.index(server)] += 1
        after = self.traffic()
        assert after == tuple(expected_counts), (
            label, "unexpected provider traffic", before, after,
        )

        request = server.requests[-1]
        assert request["method"] == "POST", (label, request["method"])
        assert request["path"] == expected_path, (label, request["path"])
        auth = request["headers"].get("authorization")
        assert auth == f"Bearer {expected_key}", (
            label, "provider authorization mismatch",
        )
        body = request["json"]
        assert isinstance(body, dict), (label, request["raw_body"])
        assert body.get("model") == expected_model, (
            label, body.get("model"), expected_model,
        )
        messages = body.get("messages")
        assert isinstance(messages, list) and any(
            isinstance(message, dict) and message.get("role") == "user" and
            PROMPT in str(message.get("content", ""))
            for message in messages
        ), (label, messages)
        for secret in SECRETS:
            assert secret.encode("utf-8") not in request["raw_body"], (
                label, "fixture credential sent in request body",
            )
        return request

    def failure(self, label, pattern, *, config=None, selector=None):
        before = self.traffic()
        proc = self.invoke(config, selector)
        self.assert_no_secrets(proc, label)
        assert proc.returncode != 0, (
            label, proc.returncode, proc.stdout, proc.stderr,
        )
        assert proc.stdout == b"", (label, proc.stdout)
        assert proc.stderr.strip() != b"", (label, "missing diagnostic")
        assert re.search(pattern, proc.stderr.lower()), (label, proc.stderr)
        after = self.traffic()
        assert after == before, (
            label, "policy failure contacted a provider", before, after,
        )

    def verify_server(self, server: Loopback, expected_path: str,
                      allowed_keys):
        allowed = {f"Bearer {key}" for key in allowed_keys}
        for request in server.requests:
            assert request["method"] == "POST", request["method"]
            assert request["path"] == expected_path, request["path"]
            assert request["headers"].get("authorization") in allowed, (
                "cross-provider authorization header",
            )
            assert isinstance(request["json"], dict), request["raw_body"]
            for secret in SECRETS:
                assert secret.encode("utf-8") not in request["raw_body"], (
                    "fixture credential sent in request body",
                )

    def run(self):
        alpha = provider_yaml(
            "alpha", self.first.root, ALPHA_KEY, "alpha-configured",
            models=["alpha-configured", "alpha-alt"],
        )
        beta = provider_yaml(
            "beta", self.second.root, BETA_KEY, "beta-configured",
            models=["beta-configured", "beta-alt"],
        )
        disabled = provider_yaml(
            "disabled", self.first.root, DISABLED_KEY, "disabled-model",
            models=["disabled-model"], enabled=False,
        )
        blocked = provider_yaml(
            "blocked", self.second.root, BLOCKED_KEY, "blocked-configured",
            models=["blocked-configured", "blocked-allowed"],
            allowed=["blocked-allowed"],
        )
        fallback = provider_yaml(
            "fallback", self.fallback.root, FALLBACK_KEY, "fallback-model",
            models=["fallback-model"],
        )

        default_cfg = self.write_config(
            "default.yaml", config_yaml("alpha", [alpha, beta]),
        )
        command_cfg = self.write_config(
            "command.yaml",
            config_yaml("alpha", [alpha, beta],
                        ask_provider="beta", ask_model="beta-command"),
        )
        askmodel_cfg = self.write_config(
            "ask-model.yaml",
            config_yaml("alpha", [alpha, beta], ask_model="alpha-command"),
        )
        guarded_cfg = self.write_config(
            "guarded.yaml",
            config_yaml("disabled", [disabled, alpha, blocked]),
        )
        blocked_command_cfg = self.write_config(
            "blocked-command.yaml",
            config_yaml("alpha", [alpha, blocked],
                        ask_provider="blocked", ask_model="blocked-other"),
        )

        discovered = self.config_home / "term-llm" / "config.yaml"
        discovered.parent.mkdir(parents=True, exist_ok=True)
        discovered.write_text(
            config_yaml("fallback", [fallback]), encoding="utf-8",
        )
        discovered.chmod(0o600)

        first_path = "/v1/chat/completions"
        second_path = "/alt/v1/chat/completions"

        # Default provider and configured model, without an ask command override.
        self.success(
            "default provider uses its configured model",
            self.first, first_path, "alpha-configured", ALPHA_KEY, FIRST_REPLY,
            config=default_cfg,
        )
        self.success(
            "-p provider overrides default and uses configured model",
            self.second, second_path, "beta-configured", BETA_KEY, SECOND_REPLY,
            config=default_cfg, selector="beta",
        )
        self.success(
            "-p NAME:MODEL overrides configured model",
            self.second, second_path, "beta-inline", BETA_KEY, SECOND_REPLY,
            config=default_cfg, selector="beta:beta-inline",
        )
        self.success(
            "-p NAME:MODEL on the default provider overrides configured model",
            self.first, first_path, "alpha-inline", ALPHA_KEY, FIRST_REPLY,
            config=default_cfg, selector="alpha:alpha-inline",
        )

        # ask.provider/ask.model command overrides and explicit -p precedence.
        self.success(
            "ask command overrides default provider and configured model",
            self.second, second_path, "beta-command", BETA_KEY, SECOND_REPLY,
            config=command_cfg,
        )
        self.success(
            "-p provider overrides command provider and uses its own model",
            self.first, first_path, "alpha-configured", ALPHA_KEY, FIRST_REPLY,
            config=command_cfg, selector="alpha",
        )
        self.success(
            "-p matching command provider keeps its command model",
            self.second, second_path, "beta-command", BETA_KEY, SECOND_REPLY,
            config=command_cfg, selector="beta",
        )
        self.success(
            "-p NAME:MODEL overrides the command model",
            self.second, second_path, "beta-inline", BETA_KEY, SECOND_REPLY,
            config=command_cfg, selector="beta:beta-inline",
        )

        # ask.model without ask.provider still targets the default provider.
        self.success(
            "ask model applies to the default provider",
            self.first, first_path, "alpha-command", ALPHA_KEY, FIRST_REPLY,
            config=askmodel_cfg,
        )
        self.success(
            "-p other provider ignores another provider's command model",
            self.second, second_path, "beta-configured", BETA_KEY, SECOND_REPLY,
            config=askmodel_cfg, selector="beta",
        )

        # --config PATH before the command beats the discovered config.
        self.success(
            "auto-discovered fallback config is active without --config",
            self.fallback, first_path, "fallback-model", FALLBACK_KEY,
            FALLBACK_REPLY,
        )
        self.success(
            "--config PATH before ask overrides discovered config",
            self.second, second_path, "beta-command", BETA_KEY, SECOND_REPLY,
            config=command_cfg,
        )
        self.success(
            "--config=PATH before ask overrides discovered config",
            self.first, first_path, "alpha-command", ALPHA_KEY, FIRST_REPLY,
            config=askmodel_cfg, attached=True,
        )

        # Disabled providers and allowed_models denials fail offline.
        self.failure(
            "disabled default provider fails before HTTP",
            DISABLED_ERROR, config=guarded_cfg,
        )
        self.failure(
            "explicit disabled provider fails before HTTP",
            DISABLED_ERROR, config=guarded_cfg,
            selector="disabled:disabled-model",
        )
        self.failure(
            "provider-only disabled selector fails before HTTP",
            DISABLED_ERROR, config=guarded_cfg, selector="disabled",
        )
        self.failure(
            "configured model excluded by allowed_models fails before HTTP",
            ALLOWED_ERROR, config=guarded_cfg, selector="blocked",
        )
        self.failure(
            "explicit model excluded by allowed_models fails before HTTP",
            ALLOWED_ERROR, config=guarded_cfg,
            selector="blocked:blocked-other",
        )
        self.success(
            "allowed_models still permits a listed explicit model",
            self.second, second_path, "blocked-allowed", BLOCKED_KEY,
            SECOND_REPLY, config=guarded_cfg,
            selector="blocked:blocked-allowed",
        )
        self.success(
            "-p overrides a disabled default provider",
            self.first, first_path, "alpha-configured", ALPHA_KEY, FIRST_REPLY,
            config=guarded_cfg, selector="alpha",
        )
        self.failure(
            "command-configured allowed_models denial fails before HTTP",
            ALLOWED_ERROR, config=blocked_command_cfg,
        )
        self.success(
            "-p overrides a blocked command selection",
            self.first, first_path, "alpha-configured", ALPHA_KEY, FIRST_REPLY,
            config=blocked_command_cfg, selector="alpha",
        )

        # Every contacted root saw only its own path and its own credentials.
        self.verify_server(self.first, first_path, (ALPHA_KEY,))
        self.verify_server(self.second, second_path, (BETA_KEY, BLOCKED_KEY))
        self.verify_server(self.fallback, first_path, (FALLBACK_KEY,))


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"not an executable file: {binary}")

    first = Loopback("/v1", FIRST_REPLY)
    second = Loopback("/alt/v1", SECOND_REPLY)
    fallback = Loopback("/v1", FALLBACK_REPLY)
    try:
        with tempfile.TemporaryDirectory(prefix="a11-precedence-") as tmp:
            root = Path(tmp).resolve()
            Checker(binary, root, first, second, fallback).run()
    finally:
        first.close()
        second.close()
        fallback.close()
    print("OK: provider precedence, --config, disabled and allowed_models gates")


if __name__ == "__main__":
    main()
