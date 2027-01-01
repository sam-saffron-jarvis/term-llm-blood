#!/usr/bin/env python3
"""A52: exercise doctor output with unsafe keys and JSON-escaped keys."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


UNSAFE_KEY_MARKER = "a52-hidden-key"
VALUE_MARKER = "a52-hidden-scalar"
ESCAPED_CONTROLS = (r"\n", r"\t", r"\u0085", r"\u009b", r"\u202e", r"\u2066",
                    r"\u2028", r"\u2029")


def check_controls(exe):
    with tempfile.TemporaryDirectory(prefix="a52-control-", dir="/tmp") as tmp:
        root = Path(tmp)
        env = {
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / var.lower()
            directory.mkdir(mode=0o700)
            env[var] = str(directory)

        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)

        def run(key, *flags):
            fixture = f"default_provider: ollama\n{key}: {VALUE_MARKER}\n"
            config.write_text(fixture, encoding="utf-8")
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", *flags],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=5,
            )
            assert config.read_text(encoding="utf-8") == fixture, "doctor modified config"
            assert VALUE_MARKER not in result.stdout + result.stderr, "scalar exposed"
            return result

        for escape in ESCAPED_CONTROLS:
            for flags in (("--json",), ()):
                result = run(f'"{UNSAFE_KEY_MARKER}{escape}suffix"', *flags)
                assert result.returncode == 1, (escape, flags, result.returncode)
                output = result.stdout + result.stderr
                assert UNSAFE_KEY_MARKER not in output, (escape, flags, "unsafe key exposed")
                # Newlines/tabs in the report layout itself are permitted.
                assert not any(chr(cp) in output for cp in (
                    *range(0x7f, 0xa0), 0x2028, 0x2029, 0x202e, 0x2066,
                )), (escape, flags, "unsafe control in diagnostic")
                if flags:
                    findings = json.loads(result.stdout)["findings"]
                    assert len(findings) == 1 and findings[0]["severity"] == "error", escape
                    assert result.stderr.strip() == "Error: doctor found problems that need attention"
                else:
                    assert output.strip(), (escape, "no human diagnostic")

        key = 'a52-unknown-key-with-"double-quotes"-and-\\backslash'
        quoted_key = json.dumps(key)
        result = run(quoted_key, "--json")  # JSON string syntax is valid YAML here.
        assert result.returncode == 0, result.returncode
        findings = json.loads(result.stdout)["findings"]
        assert len(findings) == 1, findings
        assert findings[0]["severity"] == "warn", findings
        assert findings[0]["title"] == f"unknown config key {quoted_key}", findings
        assert findings[0]["detail"].startswith("line 2:"), findings


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_control.py /absolute/path/to/term-llm")
    check_controls(Path(sys.argv[1]))
    print("OK: unsafe keys rejected without disclosure; quote/backslash key encoded")
