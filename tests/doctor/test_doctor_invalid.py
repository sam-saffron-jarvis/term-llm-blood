#!/usr/bin/env python3
"""A52: reject malformed or unsupported config without leaking values or editing it."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


CASES = (
    ("syntax", 'default_provider: a52_syntax_scalar_q7\n'
               'providers: ["a52_syntax_flow_r8", }\n',
     ("a52_syntax_scalar_q7", "a52_syntax_flow_r8")),
    ("wrong root", "- a52_sequence_scalar_s9\n", ("a52_sequence_scalar_s9",)),
    ("duplicate key", "default_provider: a52_duplicate_first_t1\n"
                      "default_provider: a52_duplicate_second_u2\n",
     ("a52_duplicate_first_t1", "a52_duplicate_second_u2")),
    ("alias", "default_provider: &a52_alias_anchor_v3 a52_alias_scalar_w4\n"
              "provider: *a52_alias_anchor_v3\n",
     ("a52_alias_anchor_v3", "a52_alias_scalar_w4")),
    ("multiple documents", "default_provider: a52_document_first_x5\n"
                           "---\ndefault_provider: a52_document_second_y6\n",
     ("a52_document_first_x5", "a52_document_second_y6")),
)


def file_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_mode, stat.st_mtime_ns, stat.st_ctime_ns


def check_case(exe, name, source, markers):
    with tempfile.TemporaryDirectory(prefix="a52-invalid-") as tmp:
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
        source = source.encode("utf-8")
        config.write_bytes(source)
        config.chmod(0o600)
        before = file_identity(config)

        title = None
        for flags in (("--json",), ()):
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", *flags],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=5,
            )
            output = result.stdout + result.stderr
            assert not any(marker in output.casefold() for marker in markers), (name, flags, "leaked a value")
            assert result.returncode == 1, (name, flags, result.returncode, output)
            assert "Error: doctor found problems that need attention" in result.stderr, (name, flags, output)
            if flags:
                report = json.loads(result.stdout)
                assert report["ran"] == ["config"], (name, report)
                assert report["skipped"] == ["db", "credentials", "mcp", "stale", "binaries"], (name, report)
                findings = report["findings"]
                assert len(findings) == 1, (name, report)
                finding = findings[0]
                assert finding["check"] == "config" and finding["severity"] == "error", (name, report)
                assert finding["fixable"] is False, (name, report)
                title = finding["title"]
                assert title, (name, report)
                if name == "syntax":
                    assert re.search(r"\bline\s+[1-9][0-9]*\b", finding["detail"], re.I), (name, report)
            else:
                assert title in result.stdout, (name, "missing human diagnosis", output)
            assert config.read_bytes() == source, (name, flags, "config content changed")
            assert file_identity(config) == before, (name, flags, "config file changed")
            assert list(config.parent.iterdir()) == [config], (name, flags, "unexpected config sibling")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_invalid.py /absolute/path/to/term-llm")
    for case in CASES:
        check_case(Path(sys.argv[1]), *case)
    print("OK: five invalid config cases rejected without value leaks or edits")
