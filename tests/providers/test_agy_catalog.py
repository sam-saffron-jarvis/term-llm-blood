#!/usr/bin/env python3
"""Canonical agy-bin catalog and developer selection do not start inference.

Run: python3 -B tests/providers/test_agy_catalog.py /absolute/path/to/term-llm
"""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from chat_session_fixture import Terminal


MODEL = "gemini-4-neon-high"
FALLBACK = "gemini-3.6-flash-high"
TOKEN = "sk-tlp-" + "abcd" * 16  # Synthetic route-shaped fixture value.


def check(binary, root):
    requests = []

    class Trap(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reject(self):
            requests.append(self.command)
            self.send_error(502)

        do_GET = do_HEAD = do_POST = do_CONNECT = reject

    env = {"LC_ALL": "C.UTF-8", "TERM": "xterm-256color", "NO_COLOR": "1",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key in ("HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
        directory = root / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    bindir = Path(env["PATH"])
    exe = Path(shutil.copy2(binary, bindir / "term-llm"))
    # No SDK and no system PATH. Treat any agy command, including ACP startup,
    # as a failure, whether the CLI notices the child failure or not.
    peer = bindir / "agy"
    peer.write_text("""#!/usr/bin/python3 -I
from pathlib import Path
Path(__file__).with_name('agy-started').touch()
raise SystemExit(91)
""", encoding="utf-8")
    peer.chmod(0o700)

    with ThreadingHTTPServer(("127.0.0.1", 0), Trap) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = root / "fixture.yaml"
        config.touch(mode=0o600)
        args = [str(exe), "--config", str(config)]
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            for proxy_providers in ("[chatgpt]", "[chatgpt, agy-bin]"):
                config.write_text(f"""default_provider: chatgpt
providers:
  chatgpt:
    model: gpt-6.2-sol-medium
    fast_model: gpt-6-luna-low
    allowed_models: [gpt-6-luna, gpt-6.2-sol]
  agy-bin:
    model: {FALLBACK}
    models: [gemini-4-neon-low, {MODEL}, {MODEL}]
    allowed_models: [{FALLBACK}, {MODEL}]
agents:
  preferences:
    developer:
      provider: agy-bin
      model: {MODEL}
      allowed_models: ['chatgpt:*', 'agy-bin:{MODEL}']
proxy:
  url: '{origin}'
  token: '{TOKEN}'
  providers: {proxy_providers}
sessions:
  enabled: false
""", encoding="utf-8")
                for flags in ((), ("--stale",)):
                    result = subprocess.run(
                        [*args, "models", "-p", "agy-bin", "--json", *flags],
                        cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                        text=True, encoding="utf-8", timeout=10,
                    )
                    assert TOKEN not in result.stdout + result.stderr, "proxy token echoed"
                    assert result.returncode == 0, ("catalog failed", flags, result.returncode)
                    ids = [row["id"] for row in json.loads(result.stdout)]
                    assert len(ids) == 2 and set(ids) == {MODEL, FALLBACK}, "wrong catalog IDs"

                with closing(Terminal(str(exe), [*args, "chat", "@developer", "--approval", "prompt"],
                                      env, root, 30, 140)) as tty:
                    tty.expect("Type a message", timeout=8)
                    tty.expect(MODEL, timeout=5)
                    footer = tty.screen().splitlines()[-1].split()
                    assert MODEL in footer and FALLBACK not in footer, "wrong preset model"
                    tty.send(b"/quit\r")
                    tty.finish()
        finally:
            server.shutdown()
            thread.join()
    assert not requests, "models or idle chat contacted the proxy"
    assert not peer.with_name("agy-started").exists(), "models or idle chat started agy"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-a35-catalog-") as temp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(temp))
    print("OK: offline agy-bin catalogs and exact developer PTY preset, no agy or proxy traffic")
