#!/usr/bin/env python3
"""A52: quoted YAML keys retain source line numbers without exposing values."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


# Include both quote styles and an escaped key spelling. The quoted values are
# legal YAML scalars; the colon and hash must not start a mapping or comment.
FIXTURE = "\r\n".join((
    "# café — 無関係: a52_comment_marker",                       # 1
    '"default_provider": "ollama"',                          # 2
    "'exec':",                                               # 3
    "  'instructions': 'a52_instruction_marker: # note'",    # 4
    "  # 🐈: a52_nested_comment_marker",                     # 5
    r'  "sugge\u0073tons": "a52_nested_value_marker: # n"',    # 6
    "",                                                      # 7
    "# naïve: a52_root_comment_marker",                      # 8
    "'default_provder': 'a52_root_value_marker: # r'",        # 9
    "",
)).encode("utf-8")
EXPECTED = (("exec.suggestons", 6), ("default_provder", 9))


def check_lines(exe):
    with tempfile.TemporaryDirectory(prefix="a52-lines-") as tmp:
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
        config.write_bytes(FIXTURE)

        def run(*flags):
            result = subprocess.run(
                [str(exe), "doctor", *flags], cwd=root, env=env,
                stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=5,
            )
            assert result.returncode == 0, (flags, result.returncode, result.stderr)
            assert "a52_" not in result.stdout, "doctor exposed a fixture value or comment"
            assert "ollama" not in result.stdout, "doctor exposed default_provider's value"
            assert config.read_bytes() == FIXTURE, "doctor modified the CRLF config"
            return result.stdout

        report = json.loads(run("--only", "config", "--skip-deferred", "--json"))
        findings = report["findings"]
        assert len(findings) == len(EXPECTED), "expected exactly two unknown-key findings"
        for finding, (key, line) in zip(findings, EXPECTED):
            assert finding["title"] == f'unknown config key "{key}"', key
            assert finding["severity"] == "warn", key
            assert finding["detail"].startswith(f"line {line}:"), (key, line)

        human = run("--only=config", "--skip-deferred")
        offset = 0
        for key, line in EXPECTED:
            title = f'unknown config key "{key}"'
            offset = human.index(title, offset) + len(title)
            offset = human.index(f"line {line}:", offset)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_lines.py /absolute/path/to/term-llm")
    check_lines(Path(sys.argv[1]))
    print("OK: quoted keys report CRLF source lines without exposing values")
