"""Compare A13's direct Chat Completions requests with pinned Go v0.9.169.

Set GO_TERM_LLM to the absolute path of the pinned executable for the live
CLI differential. Without it, check the captured Blood wire against the
same expected contract.
"""

import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from opencode_fixture import OC
from test_opencode_parity import GO_WIRE, PROMPT, capture, direct_env


CASES = (("glm-5.4", "high"), ("kimi-k3.2-flash", "max"))


def main():
    go = os.environ.get("GO_TERM_LLM")
    if go:
        assert Path(go).is_absolute(), "GO_TERM_LLM must be an absolute path to the pinned CLI"
    with OC(sys.argv[1]) as f:
        origin = urlsplit(f.url)
        assert origin.scheme == "http" and origin.hostname in {"127.0.0.1", "::1"}
        # A custom direct base disables Go's public metadata catalog. List only
        # base IDs: a suffixed ID advertised here would be an exact match and
        # Go would not split it. An unlisted suffix uses Go's effort fallback.
        f.catalog = {"data": [{"id": model} for model, _ in CASES]}
        loopback_env = f.env.copy()
        f.env.update(direct_env(f.root / "a13-parity", f.url, f.config))
        for model, effort in CASES:
            selected = f"{model}-{effort}"
            args = ("-p", f"opencode-go:{selected}", PROMPT)
            expected = {**GO_WIRE, "model": model, "effort": effort}
            blood_wire = capture(f, lambda: f.run("ask", "--text", "--no-spinner", *args))
            assert blood_wire == expected, (selected, blood_wire, expected)
            if go:
                go_root = f.root / f"go-{selected}"
                go_env = {
                    **loopback_env,
                    **direct_env(go_root, f.url, go_root / "direct.yaml"),
                }
                go_wire = capture(f, lambda: subprocess.run(
                    [go, "ask", "--text", "--no-session", *args], cwd=go_root, env=go_env,
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                ))
                assert blood_wire == go_wire, (selected, blood_wire, go_wire)
    print("A13 direct Go wire parity: OK" + (" (CLI capture)" if go else " (static contract)"))


if __name__ == "__main__":
    main()
