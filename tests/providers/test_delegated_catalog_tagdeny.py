#!/usr/bin/env python3
"""Reject invalid proxy attribution before discovery, inference or catalog traffic.

Usage: python3 -B tests/providers/test_delegated_catalog_tagdeny.py /absolute/path/to/term-llm
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


TOKEN = "sk-tlp-" + "a1" * 32
TAG = "Fixture.Workstation_1"
DIRECT_KEY = "synthetic-tagdeny-direct-key"
DISCOVERY = "/_proxy/client/v2/providers"
MODEL = "fixture-tagdeny-model"
CASES = (
    ("label-leading-punctuation", TOKEN, "-fixture-tagdeny"),
    ("label-space", TOKEN, "fixture tagdeny"),
    ("label-non-ascii", TOKEN, "fixture-tagdeny-é"),
    ("label-too-long", TOKEN, "x" * 65),
    ("token-legacy", "synthetic-tagdeny-legacy-token", TAG),
    ("token-already-tagged", TOKEN + ".Previous.Workstation", TAG),
    ("token-uppercase-hex", "sk-tlp-" + "A1" * 32, TAG),
    ("token-short-hex", TOKEN[:-1], TAG),
    ("token-non-hex", TOKEN[:-1] + "g", TAG),
)
COMMANDS = {
    "openrouter": ("ask", "--text", "--no-spinner", "--no-session", "--no-search",
                   "--tools", "none", "-p", f"openrouter:{MODEL}", "synthetic test"),
    "zen": ("models", "-p", "zen", "--json", "--refresh"),
}


def check(source, root):
    requests = []

    class Trap(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *_):
            pass

        def respond(self):
            requests.append((self.command == "GET" and self.path == DISCOVERY,
                             self.headers.get_all("Authorization") == [f"Bearer {TOKEN}.{TAG}"]))
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_CONNECT = do_HEAD = do_PUT = do_PATCH = respond
        do_DELETE = do_OPTIONS = do_TRACE = respond

    bin_dir = root / "bin"
    bin_dir.mkdir()
    exe = Path(shutil.copy2(source, bin_dir / "term-llm"))
    with HTTPServer(("127.0.0.1", 0), Trap) as server:
        origin = f"http://127.0.0.1:{server.server_port}"

        def run(provider, label, token, tag):
            home = root / f"{provider}-{label}"
            home.mkdir(mode=0o700)
            config = home / "fixture.yaml"
            config.touch(mode=0o600)
            config.write_text(f"""default_provider: {provider}
providers:
  {provider}:
    type: {provider}
    model: {MODEL}
    api_key: {DIRECT_KEY}
    base_url: {origin}/direct-trap
proxy:
  url: {origin}
  token: {json.dumps(token)}
  tag: {json.dumps(tag, ensure_ascii=False)}
  providers: [{provider}]
sessions:
  enabled: false
""", encoding="utf-8")
            env = dict(HOME=str(home), PATH=str(bin_dir), TMPDIR=str(home), TERM="dumb",
                       NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1", LC_ALL="C.UTF-8",
                       XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home),
                       XDG_DATA_HOME=str(home), XDG_STATE_HOME=str(home),
                       XDG_RUNTIME_DIR=str(home), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
            for key in ("http_proxy", "https_proxy", "all_proxy"):
                env[key] = env[key.upper()] = origin
            result = subprocess.run([exe, "--config", config, *COMMANDS[provider]],
                                    cwd=home, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=5)
            case = f"{provider}/{label}"
            output = result.stdout + result.stderr
            assert all(value.encode() not in output for value in (TOKEN, TAG, tag, token, DIRECT_KEY)), (
                f"{case}: echoed fixture input"
            )
            assert result.returncode > 0 and result.stderr.strip() and not result.stdout, (
                f"{case}: expected a graceful, stderr-only failure"
            )

        worker = Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            expected = []
            for provider in COMMANDS:
                # Valid control reaches the discovery trap, then fails on its 403.
                # This distinguishes a real pre-dispatch denial from an unusable invocation.
                run(provider, "control", TOKEN, TAG)
                expected.append((True, True))
                assert requests == expected, f"{provider}: valid tag did not reach discovery exactly once"
                for label, token, tag in CASES:
                    run(provider, label, token, tag)
                    assert requests == expected, f"{provider}/{label}: unexpected network traffic"
        finally:
            server.shutdown()
            worker.join()
        assert requests == expected, "unexpected late network traffic"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="blood-a34-tagdeny-") as tmp:
        check(Path(sys.argv[1]).resolve(strict=True), Path(tmp))
    print(f"OK: {len(CASES) * len(COMMANDS)} unsafe tag/token combinations denied before traffic")
