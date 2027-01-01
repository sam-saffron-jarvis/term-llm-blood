#!/usr/bin/env python3
"""A52: strict config key validation distinguishes absent from retained values."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


BASE = "default_provider: ollama\n"
VALUE = "a52-presence-synthetic-value"
NUMBER = "712439085"


def check_presence(exe):
    with tempfile.TemporaryDirectory(prefix="a52-presence-", dir="/tmp") as tmp:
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

        def check(case, source, status, *warnings):
            data = (BASE + source).encode("utf-8")
            config.write_bytes(data)
            before = config.stat()
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            after = config.stat()
            assert config.read_bytes() == data, (case, "config content changed")
            assert (before.st_ino, before.st_mode, before.st_mtime_ns, before.st_ctime_ns) == (
                after.st_ino, after.st_mode, after.st_mtime_ns, after.st_ctime_ns,
            ), (case, "config metadata changed")
            output = result.stdout + result.stderr
            assert VALUE not in output and NUMBER not in output, (case, "doctor echoed a fixture value")
            assert not re.search(r"\bnull\b", output, re.IGNORECASE), (case, "doctor echoed a null value")
            assert result.returncode == status, (case, status, result.returncode,
                                                 result.stdout, result.stderr)
            report = json.loads(result.stdout)
            assert report["ran"] == ["config"], report
            assert report["skipped"] == ["db", "credentials", "mcp", "stale", "binaries"], report
            expected = [("config", "warn", f'unknown config key "{path}"', True)
                        for path in warnings]
            if status:
                expected.append(("config", "error", "config failed validation", False))
            actual = [(f["check"], f["severity"], f["title"], f["fixable"])
                      for f in report["findings"]]
            assert actual == expected, (case, actual, expected)

        for value, status in (
            ("", 0), (" ~", 0), (" null", 0), (" Null", 0), (" NULL", 0),
            (" {}", 0), (" {child: {leaf: ~}, other: NULL}", 0),
            ("\n      child:\n        leaf: null\n      other:", 0),
            (" 0", 1), (f" {NUMBER}", 1), (" 'null'", 1), (' ""', 1),
            (" false", 1), (" []", 1), (" [null]", 1),
            (f" {{child: {{leaf: {VALUE}}}, other: ~}}", 1),
        ):
            check(f"presence {value!r}", f"memory:\n  secrets:\n    disabel:{value}\n", status,
                  "memory.secrets.disabel")

        for value, status in (("{child: NULL}", 0), (VALUE, 1)):
            check("memory-level typo", f"memory:\n  exclude_path: {value}\n", status,
                  "memory.exclude_path")
            check("top-level keepalive typo", f"prompt_cache_keepalive:\n  enabld: {value}\n",
                  status, "prompt_cache_keepalive.enabld")

        # Both provider names must be walked, without coalescing the warnings.
        providers = """\
providers:
  FixtureEngine:
    type: ollama
    prompt_cache_keepalive:
      enabld: {upper}
  fixture-local:
    type: ollama
    prompt_cache_keepalive:
      enabld: {lower}
"""
        provider_warnings = ("providers.FixtureEngine.prompt_cache_keepalive.enabld",
                             "providers.fixture-local.prompt_cache_keepalive.enabld")
        check("absent provider typo", "providers:\n  ollama:\n    prompt_cache_keepalive:\n"
              "      enabld: {child: ~}\n", 0, "providers.ollama.prompt_cache_keepalive.enabld")
        for upper, lower in (("0", "null"), ("null", "0")):
            check("one retained provider typo", providers.format(upper=upper, lower=lower),
                  1, *provider_warnings)

        mixed = f"""\
ordinary_typo: {VALUE}
memori:
  secrets:
    disabel: {VALUE}
"memory.secrets.disabel": {VALUE}
"""
        ordinary = ("ordinary_typo", "memori", "memory.secrets.disabel")
        check("ordinary keys and hidden descendants", mixed, 0, *ordinary)
        check("one aggregate error for mixed and repeated typos", mixed + f"""\
memory:
  exclude_path: {VALUE}
  secrets:
    pattrns: [{VALUE}]
prompt_cache_keepalive:
  enabld: false
""" + providers.format(upper="0", lower="'null'"), 1, *ordinary,
              "memory.exclude_path", "memory.secrets.pattrns", "prompt_cache_keepalive.enabld",
              *provider_warnings)
        check("MCP remains strict on null", "mcp:\n  serverz: null\n", 1, "mcp.serverz")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_presence.py /absolute/path/to/term-llm")
    check_presence(Path(sys.argv[1]))
    print("OK: doctor distinguishes absent and retained strict keys without value leaks or writes")
