#!/usr/bin/env python3
"""Widgets: --enable-widgets, --disable-widgets, --widgets-dir, /widgets/ proxying ($PORT & $SOCKET), and /admin/widgets/*."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from web_fixture import Web, setup


WIDGET_SERVER_PY = r'''
import http.server
import json
import os
import socket
import socketserver
import sys
import time
import urllib.parse
import urllib.request

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        if self.path == "/status204":
            self.send_response(204)
            self.send_header("X-Widget-Reply", "empty")
            self.end_headers()
            return
        if self.path == "/binary":
            raw = bytes([0, 1, 2, 3, 255, 128, 42])
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)
            return
        if self.path == "/cookies":
            raw = b"cookies-ok"
            self.send_response(200)
            self.send_header("Set-Cookie", "a=1; Path=/")
            self.send_header("Set-Cookie", "b=2; HttpOnly")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)
            return
        if self.path == "/slow":
            time.sleep(2.0)
            raw = b"slow-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)
            return
        if self.path == "/sse":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for i in range(5):
                try:
                    self.wfile.write(f"data: {i}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.6)
            return
        if self.path == "/big":
            total = 20 * 1024 * 1024
            chunk = b"x" * (256 * 1024)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(total))
            self.end_headers()
            if self.command != "HEAD":
                rem = total
                while rem > 0:
                    part = chunk if rem >= len(chunk) else chunk[:rem]
                    self.wfile.write(part)
                    rem -= len(part)
            return
        if self.path.startswith("/callback?"):
            qs = urllib.parse.parse_qs(self.path.split("?", 1)[1])
            url = qs["url"][0]
            tok = qs["tok"][0]
            r = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    raw = f"cb {resp.status}".encode("utf-8")
            except Exception as e:
                raw = f"err {e}".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if self.path == "/biglen":
            self.connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 18446744073709551615\r\nConnection: close\r\n\r\nhi")
            self.close_connection = True
            return
        if self.path == "/badchunk":
            self.connection.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\nffffffffffffffff\r\nabc")
            self.close_connection = True
            return
        payload = {
            "method": self.command,
            "path": self.path,
            "pid": os.getpid(),
            "body": body.decode("utf-8", errors="replace"),
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "env": {
                "id": os.environ.get("TERM_LLM_WIDGET_ID", ""),
                "mount": os.environ.get("TERM_LLM_WIDGET_MOUNT", ""),
                "base_path": os.environ.get("TERM_LLM_WIDGET_BASE_PATH", ""),
                "base_path_short": os.environ.get("BASE_PATH", ""),
                "host": os.environ.get("TERM_LLM_WIDGET_HOST", ""),
                "port": os.environ.get("TERM_LLM_WIDGET_PORT", ""),
                "socket": os.environ.get("TERM_LLM_WIDGET_SOCKET", ""),
            },
        }
        data = json.dumps(payload).encode("utf-8")
        status = 201 if self.command == "POST" and self.path.startswith("/created") else 200
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Widget-Reply", "pong")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle
    do_OPTIONS = _handle


class UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        req, _ = super().get_request()
        return req, ("unix", 0)


mode = sys.argv[1]
target = sys.argv[2]
if mode == "slowport":
    time.sleep(0.8)
    mode = "port"
print(f"WIDGET_STDOUT_READY:{os.environ.get('TERM_LLM_WIDGET_ID', '')}", flush=True)
if mode == "port":
    server = http.server.ThreadingHTTPServer(("127.0.0.1", int(target)), Handler)
    server.serve_forever()
elif mode == "socket":
    if os.path.exists(target):
        os.unlink(target)
    server = UnixHTTPServer(target, Handler)
    server.serve_forever()
else:
    sys.exit(2)
'''


def start_server(exe: Path, cwd: Path, env: dict, extra_args: list[str]):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = sp.Popen(
        [str(exe), "serve", "web", *extra_args, "--port", str(port)],
        cwd=cwd,
        env=env,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
    )
    for _ in range(200):
        if proc.poll() is not None:
            raise AssertionError(proc.stdout.read()[:800])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc, port
        except OSError:
            time.sleep(0.02)
    proc.kill()
    raise AssertionError("server did not start")


def stop_server(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    return proc.stdout.read().decode("utf-8", errors="replace") if proc.stdout else ""


def req_raw(port: int, method: str, path: str, body: bytes = b"", headers: dict | None = None, timeout: float = 20):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body, headers or {})
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()
    finally:
        conn.close()


def req(port: int, method: str, path: str, body: bytes = b"", headers: dict | None = None, timeout: float = 20):
    st, msg, raw = req_raw(port, method, path, body, headers, timeout=timeout)
    return st, {k.lower(): v for k, v in msg.items()}, raw


def write_widget(widgets_dir: Path, widget_id: str, yaml_text: str):
    d = widgets_dir / widget_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "widget.yaml").write_text(yaml_text)
    return d


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def main():
    binary = Path(sys.argv[1]).resolve()
    token = "widgets-test-secret"
    auth = {"Authorization": f"Bearer {token}"}

    with tempfile.TemporaryDirectory() as tmp_raw:
        tmp = Path(tmp_raw)
        home = tmp / "home"
        home.mkdir()
        exe, env = setup(str(binary), home)
        # Keep XDG config inside temp home so real user widgets are never touched.
        env["XDG_CONFIG_HOME"] = str(home / ".config")

        script = tmp / "fake_widget.py"
        script.write_text(WIDGET_SERVER_PY)
        py = sys.executable

        widgets_dir = tmp / "widgets"
        widgets_dir.mkdir()

        # Valid $PORT widget with custom mount and description
        write_widget(
            widgets_dir,
            "alpha",
            f'title: Alpha Port\nmount: echo-port\ndescription: Port echo widget\ncommand: ["{py}", "{script}", "port", "$PORT"]\n',
        )
        # Valid $SOCKET widget using default mount = id ("beta-sock")
        write_widget(
            widgets_dir,
            "beta-sock",
            f'title: Beta Socket\ncommand: ["{py}", "{script}", "socket", "$SOCKET"]\n',
        )
        # Duplicate mount (should be skipped with load error)
        write_widget(
            widgets_dir,
            "dup-mount",
            f'title: Dup\nmount: echo-port\ncommand: ["{py}", "{script}", "port", "$PORT"]\n',
        )
        # Invalid manifest: missing placeholder
        write_widget(
            widgets_dir,
            "bad-no-placeholder",
            f'title: Bad\ncommand: ["{py}", "{script}"]\n',
        )
        # Invalid manifest: mount with path traversal
        write_widget(
            widgets_dir,
            "bad-mount",
            f'title: Bad Mount\nmount: ../escape\ncommand: ["{py}", "{script}", "port", "$PORT"]\n',
        )
        # Widget whose process exits immediately during startup
        write_widget(
            widgets_dir,
            "crasher",
            f'title: Crasher\ncommand: ["{py}", "-c", "import sys; sys.exit(1)", "$PORT"]\n',
        )
        # Widget that takes ~0.8s to start (tests non-blocking startup & shared startup wait)
        write_widget(
            widgets_dir,
            "slow-start",
            f'title: Slow Start\ncommand: ["{py}", "{script}", "slowport", "$PORT"]\n',
        )
        # Directory without widget.yaml (silently skipped, no load error)
        (widgets_dir / "ignored-dir").mkdir()

        # 1. Start server with --widgets-dir and --enable-widgets (deprecated no-op warning)
        proc, port = start_server(
            exe,
            tmp,
            env,
            ["--token", token, "--widgets-dir", str(widgets_dir), "--enable-widgets"],
        )
        try:
            # --- Auth checks ---
            for method, path in [
                ("GET", "/ui/widgets"),
                ("GET", "/ui/widgets/echo-port/"),
                ("GET", "/ui/admin/widgets/status"),
                ("POST", "/ui/admin/widgets/reload"),
                ("POST", "/ui/admin/widgets/stop"),
                ("POST", "/ui/admin/widgets/echo-port/disable"),
            ]:
                st, _, _ = req(port, method, path)
                assert st == 401, f"unauthenticated {method} {path} -> {st}, want 401"

            # Cookie must NOT authorize admin POST mutations
            cookie_hdr = {"Cookie": f"term_llm_token={token}"}
            st, _, _ = req(port, "POST", "/ui/admin/widgets/stop", headers=cookie_hdr)
            assert st == 401, f"cookie POST /admin/widgets/stop -> {st}, want 401"
            st, _, _ = req(port, "POST", "/ui/admin/widgets/echo-port/disable", headers=cookie_hdr)
            assert st == 401, f"cookie POST /admin/widgets/echo-port/disable -> {st}, want 401"

            # Invalid Bearer must NEVER fall back to valid Cookie
            st, _, _ = req(
                port,
                "GET",
                "/ui/widgets/echo-port/",
                headers={"Authorization": "Bearer wrong", "Cookie": f"term_llm_token={token}"},
            )
            assert st == 401, f"invalid bearer + valid cookie -> {st}, want 401"

            # Cross-origin / same-site cookie POST to a widget must be refused
            st, _, _ = req(
                port,
                "POST",
                "/ui/widgets/echo-port/csrf",
                body=b"evil=1",
                headers={
                    "Cookie": f"term_llm_token={token}",
                    "Origin": "http://localhost:8997",
                    "Sec-Fetch-Site": "same-site",
                },
            )
            assert st in (401, 403), f"same-site cookie POST -> {st}, want 401/403"

            # --- Initial status & load errors ---
            st, hdrs, body = req(port, "GET", "/ui/admin/widgets/status", headers=auth)
            assert st == 200, (st, body)
            assert "no-store" in hdrs.get("cache-control", ""), hdrs
            status_data = json.loads(body)
            by_mount = {w["mount"]: w for w in status_data["widgets"]}
            assert set(by_mount.keys()) == {"echo-port", "beta-sock", "crasher", "slow-start"}, by_mount
            assert by_mount["echo-port"]["id"] == "alpha"
            assert by_mount["echo-port"]["title"] == "Alpha Port"
            assert by_mount["echo-port"]["description"] == "Port echo widget"
            assert by_mount["echo-port"]["state"] == "stopped"
            assert "port" not in by_mount["echo-port"] or by_mount["echo-port"]["port"] == 0
            assert by_mount["beta-sock"]["state"] == "stopped"
            load_errs = status_data.get("load_errors", [])
            assert len(load_errs) == 3, load_errs
            assert any("dup-mount" in e and "duplicate mount" in e for e in load_errs), load_errs
            assert any("bad-no-placeholder" in e for e in load_errs), load_errs
            assert any("bad-mount" in e for e in load_errs), load_errs

            # --- Index page & 307 redirects ---
            st, hdrs, body = req(port, "GET", "/ui/widgets", headers=auth)
            assert st == 200 and "text/html" in hdrs.get("content-type", ""), (st, hdrs)
            html = body.decode("utf-8")
            assert "Alpha Port" in html and 'href="widgets/echo-port/"' in html, html
            assert "Beta Socket" in html and 'href="widgets/beta-sock/"' in html, html
            assert "Load Errors" in html, html

            st, hdrs, _ = req(port, "GET", "/ui/widgets/", headers=auth)
            assert st == 307 and hdrs.get("location") == "/ui/widgets", (st, hdrs)

            st, hdrs, _ = req(port, "GET", "/ui/widgets/echo-port", headers=auth)
            assert st == 307 and hdrs.get("location") == "/ui/widgets/echo-port/", (st, hdrs)

            # --- Proxying to $PORT widget (lazy start, headers, POST, query, binary, 204) ---
            st, hdrs, body = req(
                port,
                "POST",
                "/ui/widgets/echo-port/created/item?foo=bar&x=1",
                body=b'{"hello":"world"}',
                headers={
                    **auth,
                    "Cookie": f"term_llm_token={token}",
                    "X-Api-Key": token,
                    "Content-Type": "application/json",
                    "X-Widget-Custom": "preserved",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert st == 201, (st, body)
            assert hdrs.get("x-widget-reply") == "pong", hdrs
            echoed = json.loads(body)
            assert echoed["method"] == "POST"
            assert echoed["path"] == "/created/item?foo=bar&x=1", echoed
            assert echoed["body"] == '{"hello":"world"}'
            assert echoed["headers"].get("x-widget-custom") == "preserved", echoed["headers"]
            # Sensitive credentials MUST be stripped
            for forbidden in ("authorization", "cookie", "x-api-key"):
                assert forbidden not in echoed["headers"], f"leaked {forbidden}: {echoed['headers']}"
            assert echoed["headers"].get("x-forwarded-prefix") == "/ui/widgets/echo-port", echoed["headers"]
            assert echoed["headers"].get("x-forwarded-proto") == "https", echoed["headers"]
            assert echoed["headers"].get("x-term-llm-widget") == "alpha", echoed["headers"]
            assert echoed["env"]["id"] == "alpha", echoed["env"]
            assert echoed["env"]["mount"] == "echo-port", echoed["env"]
            assert echoed["env"]["base_path"] == "/ui/widgets/echo-port", echoed["env"]
            assert echoed["env"]["base_path_short"] == "/ui/widgets/echo-port", echoed["env"]
            assert echoed["env"]["host"] == "127.0.0.1" and int(echoed["env"]["port"]) > 0, echoed["env"]
            port_pid_1 = echoed["pid"]
            # The widget must be able to receive SIGTERM: nothing blocked in it.
            widget_proc = Path(f"/proc/{port_pid_1}/status")
            if widget_proc.exists():
                blocked = [l for l in widget_proc.read_text().splitlines() if l.startswith("SigBlk:")][0]
                assert int(blocked.split()[1], 16) == 0, blocked

            # Cookie auth works for POST on /widgets/<mount>/... (same-origin)
            st, _, body = req(port, "POST", "/ui/widgets/echo-port/cookie-post", body=b"ok", headers=cookie_hdr)
            assert st == 200 and json.loads(body)["body"] == "ok", (st, body)

            # X-Api-Key auth works for /widgets/<mount>/...
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/apikey", headers={"X-Api-Key": token})
            assert st == 200 and json.loads(body)["path"] == "/apikey", (st, body)

            # 204 No Content & binary response pass-through
            st, hdrs, body = req(port, "GET", "/ui/widgets/echo-port/status204", headers=auth)
            assert st == 204 and body == b"" and hdrs.get("x-widget-reply") == "empty", (st, hdrs, body)

            st, hdrs, body = req(port, "GET", "/ui/widgets/echo-port/binary", headers=auth)
            assert st == 200 and body == bytes([0, 1, 2, 3, 255, 128, 42]), (st, body)

            # Case 5: Raw query strings with spaces/flag-only params pass through unchanged
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/?a=%20b&c", headers=auth)
            assert st == 200 and json.loads(body)["path"] == "/?a=%20b&c", (st, body)

            # Case 6: Repeated Set-Cookie headers are preserved and no X-Frame-Options: DENY is injected
            st, msg, body = req_raw(port, "GET", "/ui/widgets/echo-port/cookies", headers=auth)
            assert st == 200 and body == b"cookies-ok", (st, body)
            cookies = msg.get_all("Set-Cookie") or []
            assert cookies == ["a=1; Path=/", "b=2; HttpOnly"], f"repeated Set-Cookie lost: {cookies!r}"
            assert msg.get("X-Frame-Options") is None, f"unexpected X-Frame-Options: {msg.get('X-Frame-Options')!r}"

            # Case 7: OPTIONS passes through and X-Forwarded-For is set
            st, _, body = req(port, "OPTIONS", "/ui/widgets/echo-port/preflight", headers=auth)
            assert st == 200, (st, body)
            opt_echo = json.loads(body)
            assert opt_echo["method"] == "OPTIONS", opt_echo
            assert opt_echo["headers"].get("x-forwarded-for"), opt_echo["headers"]

            # Case 1: Overflowing Content-Length and chunk length must never crash server
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/biglen", headers=auth)
            assert st == 502, f"biglen -> {st}, want 502 ({body!r})"
            try:
                st, _, body = req(port, "GET", "/ui/widgets/echo-port/badchunk", headers=auth)
                assert st == 502, f"badchunk -> {st}, want 502 ({body!r})"
            except (http.client.IncompleteRead, http.client.HTTPException, OSError):
                pass
            # Server must still be alive and healthy after malformed widget replies
            st, _, _ = req(port, "GET", "/ui/v1/sessions", headers=auth)
            assert st == 200, f"server unhealthy after badchunk: {st}"
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/after-bad", headers=auth)
            assert st == 200 and json.loads(body)["path"] == "/after-bad", (st, body)

            # Case 2: Non-blocking concurrency (slow request, callback into server, shared slow startup)
            slow_res = {}
            def run_slow_widget():
                slow_res["res"] = req(port, "GET", "/ui/widgets/echo-port/slow", headers=auth)
            t_slow = threading.Thread(target=run_slow_widget)
            t_slow.start()
            time.sleep(0.15)
            t0 = time.monotonic()
            st_s, _, _ = req(port, "GET", "/ui/v1/sessions", headers=auth)
            st_w, _, _ = req(port, "GET", "/ui/widgets/echo-port/fast-during-slow", headers=auth)
            dt = time.monotonic() - t0
            assert st_s == 200 and st_w == 200 and dt < 1.2, (st_s, st_w, dt)
            t_slow.join(timeout=10)
            assert not t_slow.is_alive() and slow_res["res"][0] == 200 and slow_res["res"][2] == b"slow-ok", slow_res

            cb_qs = urllib.parse.urlencode({"url": f"http://127.0.0.1:{port}/ui/v1/sessions", "tok": token})
            st, _, body = req(port, "GET", f"/ui/widgets/echo-port/callback?{cb_qs}", headers=auth)
            assert st == 200 and body == b"cb 200", f"widget callback failed: {st} {body!r}"

            # Two concurrent requests to a slow-starting widget share one startup and don't block /v1/sessions
            ss_res = {}
            def run_ss(key: str):
                ss_res[key] = req(port, "GET", f"/ui/widgets/slow-start/{key}", headers=auth)
            t_ss1 = threading.Thread(target=run_ss, args=("one",))
            t_ss2 = threading.Thread(target=run_ss, args=("two",))
            t_ss1.start()
            time.sleep(0.05)
            t_ss2.start()
            time.sleep(0.1)
            t0 = time.monotonic()
            st_s, _, _ = req(port, "GET", "/ui/v1/sessions", headers=auth)
            dt = time.monotonic() - t0
            assert st_s == 200 and dt < 0.6, f"/v1/sessions blocked during widget start: {st_s} ({dt:.2f}s)"
            t_ss1.join(timeout=10)
            t_ss2.join(timeout=10)
            assert ss_res["one"][0] == 200 and ss_res["two"][0] == 200, ss_res
            assert json.loads(ss_res["one"][2])["pid"] == json.loads(ss_res["two"][2])["pid"], "duplicate widget start"

            # Case 3: Streaming SSE arrives immediately & 20 MiB response streams cleanly
            t0 = time.monotonic()
            sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                sse_conn.request("GET", "/ui/widgets/echo-port/sse", headers=auth)
                sse_resp = sse_conn.getresponse()
                assert sse_resp.status == 200, sse_resp.status
                first_line = sse_resp.readline()
                first_dt = time.monotonic() - t0
                assert first_line == b"data: 0\n" and first_dt < 1.5, (first_line, first_dt)
            finally:
                sse_conn.close()

            st, _, big_body = req(port, "GET", "/ui/widgets/echo-port/big", headers=auth)
            assert st == 200 and len(big_body) == 20 * 1024 * 1024, (st, len(big_body))

            # Status now shows echo-port running with its port
            st, _, body = req(port, "GET", "/ui/admin/widgets/status", headers=auth)
            by_mount = {w["mount"]: w for w in json.loads(body)["widgets"]}
            assert by_mount["echo-port"]["state"] == "running" and by_mount["echo-port"]["port"] > 0, by_mount

            # --- Proxying to $SOCKET widget ---
            st, _, body = req(port, "GET", "/ui/widgets/beta-sock/ping?via=unix", headers=auth)
            assert st == 200, (st, body)
            sock_echo = json.loads(body)
            assert sock_echo["path"] == "/ping?via=unix", sock_echo
            assert sock_echo["headers"].get("x-term-llm-widget") == "beta-sock", sock_echo["headers"]
            assert sock_echo["env"]["socket"].endswith("/beta-sock.sock"), sock_echo["env"]
            sock_path = Path(sock_echo["env"]["socket"])
            assert sock_path.exists()
            sock_pid = sock_echo["pid"]

            # --- Per-widget stop leaves other widget running ---
            st, _, body = req(port, "POST", "/ui/admin/widgets/echo-port/stop", headers=auth)
            assert st == 200, (st, body)
            stop_resp = json.loads(body)
            assert stop_resp["ok"] is True
            by_mount = {w["mount"]: w for w in stop_resp["widgets"]}
            assert by_mount["echo-port"]["state"] == "stopped", by_mount
            assert by_mount["beta-sock"]["state"] == "running", by_mount
            assert not pid_alive(port_pid_1), f"stopped widget pid {port_pid_1} still alive"

            # Next request lazily restarts echo-port with a new pid
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/restarted", headers=auth)
            assert st == 200, (st, body)
            port_pid_2 = json.loads(body)["pid"]
            assert port_pid_2 != port_pid_1

            # --- Disable persists to widgets.yaml, stops process, refuses proxy with 404 ---
            st, _, body = req(port, "POST", "/ui/admin/widgets/echo-port/disable", headers=auth)
            assert st == 200, (st, body)
            dis_resp = json.loads(body)
            assert dis_resp["ok"] is True
            by_mount = {w["mount"]: w for w in dis_resp["widgets"]}
            assert by_mount["echo-port"]["state"] == "disabled", by_mount
            assert (widgets_dir / "widgets.yaml").is_file()
            assert "alpha" in (widgets_dir / "widgets.yaml").read_text()

            st, _, body = req(port, "GET", "/ui/widgets/echo-port/", headers=auth)
            assert st == 404 and b"disabled" in body.lower(), (st, body)

            # Re-enable updates widgets.yaml and allows lazy start again
            st, _, body = req(port, "POST", "/ui/admin/widgets/echo-port/enable", headers=auth)
            assert st == 200, (st, body)
            en_resp = json.loads(body)
            by_mount = {w["mount"]: w for w in en_resp["widgets"]}
            assert by_mount["echo-port"]["state"] == "stopped", by_mount
            st, _, body = req(port, "GET", "/ui/widgets/echo-port/back", headers=auth)
            assert st == 200 and json.loads(body)["path"] == "/back", (st, body)

            # --- Stop all widgets ---
            st, _, body = req(port, "POST", "/ui/admin/widgets/stop", headers=auth)
            assert st == 200 and json.loads(body) == {"ok": True}, (st, body)
            assert not pid_alive(sock_pid), f"socket widget pid {sock_pid} still alive after stop"
            assert not sock_path.exists(), f"socket file {sock_path} not cleaned up"

            # --- Admin error/method matrix ---
            for method, path, want_status in [
                ("GET", "/ui/admin/widgets/stop", 405),
                ("GET", "/ui/admin/widgets/reload", 405),
                ("POST", "/ui/admin/widgets/status", 405),
                ("GET", "/ui/admin/widgets/echo-port/disable", 405),
                ("POST", "/ui/admin/widgets/missing/disable", 404),
                ("POST", "/ui/admin/widgets/missing/stop", 404),
                ("POST", "/ui/admin/widgets/echo-port/delete", 404),
                ("POST", "/ui/admin/widgets/echo-port", 404),
                ("GET", "/ui/widgets/nonexistent/", 404),
            ]:
                st, hdrs, _ = req(port, method, path, headers=auth)
                assert st == want_status, f"{method} {path} -> {st}, want {want_status}"
                if method == "GET" and path.endswith("/disable"):
                    assert hdrs.get("allow") == "POST", hdrs

            # --- Startup failure enters error state, reload resets it ---
            st, _, body = req(port, "GET", "/ui/widgets/crasher/", headers=auth)
            assert st == 502, (st, body)
            st, _, body = req(port, "GET", "/ui/admin/widgets/status", headers=auth)
            by_mount = {w["mount"]: w for w in json.loads(body)["widgets"]}
            assert by_mount["crasher"]["state"] == "error" and by_mount["crasher"].get("error"), by_mount["crasher"]
            st, _, body = req(port, "GET", "/ui/widgets/crasher/", headers=auth)
            assert st == 502 and b"in error state" in body, (st, body)

            # --- Reload picks up newly added widget, resets error state, & rejects symlink widgets.yaml ---
            write_widget(
                widgets_dir,
                "gamma",
                f'title: Gamma Fresh\ncommand: ["{py}", "{script}", "port", "$PORT"]\n',
            )
            st, _, body = req(port, "POST", "/ui/admin/widgets/reload", headers=auth)
            assert st == 200, (st, body)
            rel = json.loads(body)
            assert rel["ok"] is False and len(rel.get("errors", [])) == 3, rel
            st, _, body = req(port, "GET", "/ui/admin/widgets/status", headers=auth)
            by_mount = {w["mount"]: w for w in json.loads(body)["widgets"]}
            assert by_mount["crasher"]["state"] == "stopped", by_mount["crasher"]
            st, _, body = req(port, "GET", "/ui/widgets/gamma/hello", headers=auth)
            assert st == 200 and json.loads(body)["env"]["id"] == "gamma", (st, body)

            # Symlink widgets.yaml must be refused and reported in reload errors
            secret_target = tmp / "outside.yaml"
            secret_target.write_text("disabled:\n  - gamma\n")
            (widgets_dir / "widgets.yaml").unlink()
            (widgets_dir / "widgets.yaml").symlink_to(secret_target)
            st, _, body = req(port, "POST", "/ui/admin/widgets/reload", headers=auth)
            assert st == 200, (st, body)
            rel_sym = json.loads(body)
            assert any("symlink" in e.lower() or "regular file" in e.lower() for e in rel_sym.get("errors", [])), rel_sym

            # Clean stop before server shutdown
            st, _, _ = req(port, "POST", "/ui/admin/widgets/stop", headers=auth)
            assert st == 200
        finally:
            out = stop_server(proc)
        assert "--enable-widgets is deprecated" in out, f"missing deprecation warning in stderr: {out!r}"
        assert "WIDGET_STDOUT_READY:alpha" in out, f"widget stdout missing from server stderr: {out!r}"

        # 2. --disable-widgets disables widget routes
        proc2, port2 = start_server(
            exe,
            tmp,
            env,
            ["--token", token, "--widgets-dir", str(widgets_dir), "--disable-widgets"],
        )
        try:
            st, _, _ = req(port2, "POST", "/ui/admin/widgets/reload", headers=auth)
            assert st in (404, 405), f"--disable-widgets POST /admin/widgets/reload -> {st}"
            st, _, _ = req(port2, "POST", "/ui/admin/widgets/stop", headers=auth)
            assert st in (404, 405), f"--disable-widgets POST /admin/widgets/stop -> {st}"
            st, _, _ = req(port2, "POST", "/ui/widgets/echo-port/test", headers=auth)
            assert st in (404, 405), f"--disable-widgets POST /widgets/echo-port/test -> {st}"
        finally:
            stop_server(proc2)

        # 3. serve.widgets_dir in config.yaml works without --widgets-dir flag
        cfg_widgets = tmp / "cfg-widgets"
        cfg_widgets.mkdir()
        write_widget(
            cfg_widgets,
            "from-cfg",
            f'title: From Config\ncommand: ["{py}", "{script}", "port", "$PORT"]\n',
        )
        cfg_path = Path(env["TERM_LLM_CONFIG"])
        cfg_text = cfg_path.read_text()
        if "serve:\n" in cfg_text:
            cfg_text = cfg_text.replace("serve:\n", f"serve:\n  widgets_dir: {cfg_widgets}\n", 1)
        else:
            cfg_text += f"\nserve:\n  widgets_dir: {cfg_widgets}\n"
        cfg_path.write_text(cfg_text)
        proc3, port3 = start_server(exe, tmp, env, ["--token", token])
        try:
            st, _, body = req(port3, "GET", "/ui/admin/widgets/status", headers=auth)
            assert st == 200, (st, body)
            mounts = [w["mount"] for w in json.loads(body)["widgets"]]
            assert mounts == ["from-cfg"], mounts
            st, _, body = req(port3, "GET", "/ui/widgets/from-cfg/cfg-check", headers=auth)
            assert st == 200 and json.loads(body)["path"] == "/cfg-check", (st, body)
            req(port3, "POST", "/ui/admin/widgets/stop", headers=auth)
        finally:
            stop_server(proc3)

        # 4. Case 4: GET and POST to a widget succeed during a blocked running chat turn
        turn_started = threading.Event()
        turn_release = threading.Event()

        class SlowLLMHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                c1 = json.dumps({
                    "id": "chatcmpl-widget-turn",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Working... "}, "finish_reason": None}],
                })
                self.wfile.write(f"data: {c1}\n\n".encode())
                self.wfile.flush()
                turn_started.set()
                turn_release.wait(timeout=10)
                c2 = json.dumps({
                    "id": "chatcmpl-widget-turn",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"content": "done."}, "finish_reason": "stop"}],
                })
                self.wfile.write(f"data: {c2}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        llm_srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowLLMHandler)
        llm_port = llm_srv.server_address[1]
        threading.Thread(target=llm_srv.serve_forever, daemon=True).start()
        try:
            w_turn = Web(
                str(binary),
                "--token",
                token,
                "--widgets-dir",
                str(cfg_widgets),
                auth=True,
                base_url=f"http://127.0.0.1:{llm_port}/v1",
            )
            with w_turn:
                turn_res = {}
                jauth = {**auth, "Content-Type": "application/json"}

                def run_turn():
                    conn = http.client.HTTPConnection("127.0.0.1", w_turn.port, timeout=15)
                    try:
                        conn.request(
                            "POST",
                            "/ui/v1/responses",
                            json.dumps({"input": "Hold turn open", "stream": True, "client_message_id": "c-wturn"}).encode(),
                            {**jauth, "Accept": "text/event-stream"},
                        )
                        r = conn.getresponse()
                        turn_res["status"] = r.status
                        turn_res["body"] = r.read()
                    finally:
                        conn.close()

                t_turn = threading.Thread(target=run_turn)
                t_turn.start()
                assert turn_started.wait(timeout=10), "slow chat turn did not start"
                try:
                    st, _, body = req(w_turn.port, "GET", "/ui/widgets/from-cfg/during-turn", headers=auth)
                    assert st == 200 and json.loads(body)["path"] == "/during-turn", (st, body)
                    st, _, body = req(
                        w_turn.port,
                        "POST",
                        "/ui/widgets/from-cfg/during-turn-post",
                        body=b'{"during":"turn"}',
                        headers={**auth, "Content-Type": "application/json"},
                    )
                    assert st == 200, (st, body)
                    posted = json.loads(body)
                    assert posted["method"] == "POST" and posted["body"] == '{"during":"turn"}', posted
                finally:
                    turn_release.set()
                t_turn.join(timeout=10)
                assert not t_turn.is_alive() and turn_res.get("status") == 200, turn_res
                req(w_turn.port, "POST", "/ui/admin/widgets/stop", headers=auth)
        finally:
            llm_srv.shutdown()
            llm_srv.server_close()

    print("ok: web widgets")


if __name__ == "__main__":
    main()
