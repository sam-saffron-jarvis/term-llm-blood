#!/usr/bin/env python3
"""A52: doctor distinguishes absent values from retained strict config typos."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


BASE = "default_provider: ollama\nproviders:\n  ollama:\n    model: a52-strictkeys-fixture\n"
MARKER = "a52-synthetic-private-value"
SCOPES = (
    ("memory", "memory:\n", "  ", "exclude_path", "exclude_paths", " []"),
    ("memory.secrets", "memory:\n  secrets:\n", "    ", "patterms", "patterns", " []"),
    ("prompt_cache_keepalive", "prompt_cache_keepalive:\n", "  ", "inteval", "interval", " 60s"),
    ("providers.ollama.prompt_cache_keepalive", "    prompt_cache_keepalive:\n", "      ",
     "inteval", "interval", " 60s"),
)


def cases():
    for scope, parent, indent, typo, good, value in SCOPES:
        warning = (f'unknown config key "{scope}.{typo}"',)

        def entry(key, suffix):
            return BASE + parent + indent + key + ":" + suffix + "\n"

        yield scope + "/typo", entry(typo, value), 1, warning
        yield scope + "/corrected", entry(good, value), 0, ()
        for label, suffix in (
            ("implicit-null", ""), ("tilde", " ~"), ("null", " null"),
            ("titlecase-null", " Null"), ("uppercase-null", " NULL"),
            ("recursive-null", " {outer: {inner: null}}"), ("empty-map", " {}"),
        ):
            yield scope + "/" + label, entry(typo, suffix), 0, warning
        for label, suffix in (
            ("empty-string", ' ""'), ("quoted-null", ' "null"'),
            ("false", " false"), ("zero", " 0"), ("empty-sequence", " []"),
            ("retained-child", f' {{outer: {{absent: null, retained: "{MARKER}"}}}}'),
        ):
            yield scope + "/" + label, entry(typo, suffix), 1, warning

    yield "literal-dotted-key", BASE + '"memory.secrets.patterms": []\n', 0, (
        'unknown config key "memory.secrets.patterms"',
    )
    yield "unknown-parent", BASE + "memorie:\n  secrets:\n    patterms: []\n", 0, (
        'unknown config key "memorie"',
    )
    yield "mcp-still-strict-with-null", BASE + "mcp:\n  servers:\n    synthetic:\n      agent: null\n", 1, (
        'unknown config key "mcp.servers.synthetic.agent"',
    )
    yield "multiple-strict-domains", BASE + (
        "    prompt_cache_keepalive:\n      inteval: 60s\n"
        "memory:\n  secrets:\n    patterms: []\n"
    ), 1, (
        'unknown config key "providers.ollama.prompt_cache_keepalive.inteval"',
        'unknown config key "memory.secrets.patterms"',
    )


def check(exe, source, status, warnings):
    with tempfile.TemporaryDirectory(prefix="a52-strictkeys-", dir="/tmp") as tmp:
        root = Path(tmp)
        env = {"PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1", "TERM_LLM_OFFLINE": "1"}
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / var.lower()
            directory.mkdir(mode=0o700)
            env[var] = str(directory)

        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        data = source.encode("utf-8")
        config.write_bytes(data)
        config.chmod(0o600)
        before = config.stat()
        result = subprocess.run(
            [str(exe), "doctor", "--only", "config", "--skip-deferred", "--json"],
            cwd=root, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=5,
        )
        after = config.stat()
        assert config.read_bytes() == data, "doctor modified configuration contents"
        assert (before.st_ino, before.st_mode, before.st_mtime_ns) == (
            after.st_ino, after.st_mode, after.st_mtime_ns,
        ), "doctor changed configuration metadata"
        assert MARKER not in result.stdout and MARKER not in result.stderr, "doctor leaked a config value"
        report = json.loads(result.stdout)
        assert report["ran"] == ["config"], report["ran"]
        assert report["skipped"] == ["db", "credentials", "mcp", "stale", "binaries"], report["skipped"]
        expected = [("config", "warn", title) for title in warnings]
        if status == 1:
            expected.append(("config", "error", "config failed validation"))
        findings = [(f["check"], f["severity"], f["title"]) for f in report["findings"]]
        assert (result.returncode, findings) == (status, expected), (
            "expected", status, expected, "got", result.returncode, findings,
        )


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_strictkeys.py /absolute/path/to/term-llm")
    failures = []
    count = 0
    for name, source, status, warnings in cases():
        count += 1
        try:
            check(Path(sys.argv[1]), source, status, warnings)
        except (AssertionError, ValueError) as err:
            failures.append(f"{name}: {err}")
    if failures:
        raise SystemExit(f"FAIL: {len(failures)}/{count} strict key cases\n" + "\n".join(failures))
    print(f"OK: {count} doctor strict key cases matched expected exits and warnings without edits or value leaks")
