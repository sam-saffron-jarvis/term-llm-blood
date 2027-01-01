#!/usr/bin/env python3
"""A52: doctor validates duplicates only within recognized HTTP header maps."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


BASE = "default_provider: ollama\n"
HEADER = "X-A52-Synthetic-Fixture"
FIRST = "a52-synthetic-header-value-one"
SECOND = "a52-synthetic-header-value-two"


def check_headers(exe):
    with tempfile.TemporaryDirectory(prefix="a52-headerscli-", dir="/tmp") as tmp:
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
        config.touch(mode=0o600)

        def check(case, source, *, invalid=False, warnings=()):
            data = (BASE + source).encode("utf-8")
            config.write_bytes(data)
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert config.read_bytes() == data, (case, "config content changed")
            output = (result.stdout + result.stderr).casefold()
            for marker in (HEADER, FIRST, SECOND):
                assert marker.casefold() not in output, (case, "doctor echoed a fixture marker")
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], (case, report["ran"])
            expected = [("config", "warn", f'unknown config key "{path}"', True)
                        for path in warnings]
            if invalid:
                expected.append(("config", "error", "config failed validation", False))
            actual = [(f["check"], f["severity"], f["title"], f["fixable"])
                      for f in report["findings"]]
            assert (result.returncode, actual) == (int(invalid), expected), (
                case, result.returncode, actual, expected,
            )

        collision = f"{{{HEADER}: {FIRST}, {HEADER.lower()}: {SECOND}}}"
        padded = f'{{{HEADER}: {FIRST}, " {HEADER} ": {SECOND}}}'
        provider = "providers:\n  ollama:\n    headers: "
        check("case collision", provider + collision + "\n", invalid=True)
        check("trim collision", provider + padded + "\n", invalid=True)
        check("dynamic provider collision", f"""\
providers:
  fixture-engine:
    type: ollama
    headers: {collision}
""", invalid=True)
        check("collision under skipped warning traversal", f"""\
Providers:
  ollama:
    headers: {collision}
""", invalid=True, warnings=("Providers",))
        check("distinct names in one map", provider +
              f"{{{HEADER}: {FIRST}, {HEADER}-Other: {SECOND}}}\n")
        check("same name in separate maps", f"""\
providers:
  ollama:
    headers: {{{HEADER}: {FIRST}}}
  fixture-engine:
    type: ollama
    headers: {{{HEADER.lower()}: {SECOND}}}
""")
        check("case-distinct environment keys", f"""\
providers:
  ollama:
    env: {{A52_SYNTHETIC_ENV: {FIRST}, a52_synthetic_env: {SECOND}}}
""")
        check("unrecognized header map", f"""\
fixture_unknown:
  headers: {collision}
""", warnings=("fixture_unknown",))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_headerscli.py /absolute/path/to/term-llm")
    check_headers(Path(sys.argv[1]))
    print("OK: doctor rejects header collisions and accepts distinct, separate, or non-header maps")
