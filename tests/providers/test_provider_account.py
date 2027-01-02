#!/usr/bin/env python3
"""A provider `account` that can't work is refused before any request."""

from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def main(binary):
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.path)
            self.send_error(500)

        do_GET = do_POST

        def log_message(self, *_):
            pass

    with tempfile.TemporaryDirectory(prefix="provider-account-") as temp, \
            HTTPServer(("127.0.0.1", 0), Provider) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        root = Path(temp)
        config = root / "config.yaml"

        def ask(name, block):
            config.write_text(f"providers:\n  {name}:\n    model: tiny\n"
                              f"    base_url: http://127.0.0.1:{server.server_port}/v1\n{block}", encoding="utf-8")
            config.chmod(0o600)
            return subprocess.run(
                [binary, "--config", str(config), "ask", "--no-session", "-p", f"{name}:tiny", "hello"],
                cwd=root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                env={"HOME": temp, "XDG_CONFIG_HOME": temp, "XDG_DATA_HOME": temp, "PATH": "/usr/bin:/bin"})

        for name, block, error in (
            ("ollama", "    account: work\n",
             'provider "ollama": account is only supported for chatgpt, copilot and grok'),
            ("local", "    type: openai_compatible\n    account: work\n",
             'provider "local": account is only supported for chatgpt, copilot and grok'),
            ("copilot", "    account: Bad.Name\n",
             'provider "copilot": invalid account name "Bad.Name": use lowercase letters, digits, - and _'),
        ):
            result = ask(name, block)
            assert result.returncode == 1 and result.stdout == "" and error in result.stderr, result
            assert not requests, requests

        # Without the setting the same provider is contacted.
        assert ask("local", "    type: openai_compatible\n").returncode != 0 and requests
        server.shutdown()
    print("OK: unusable provider accounts are refused before any request")


if __name__ == "__main__":
    main(str(Path(sys.argv[1]).resolve()))
