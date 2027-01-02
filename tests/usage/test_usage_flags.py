#!/usr/bin/env python3
"""Tests for all Go usage flags, completions, and validation rules."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run_cli(binary, root, env, *args):
    return subprocess.run(
        [str(binary), *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )


def make_env(root: Path):
    env = {"LANG": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}
    for name in (
        "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
    ):
        d = root / name.lower()
        d.mkdir(mode=0o700, exist_ok=True)
        env[name] = str(d)
    return env


def check(binary: Path, root: Path):
    env = make_env(root)

    # 1. All Go flags appear in `usage --help`.
    help_proc = run_cli(binary, root, env, "usage", "--help")
    assert help_proc.returncode == 0, help_proc
    for flag in (
        "--days", "--daily", "--copilot-scope", "--copilot-entity",
        "--year", "--month", "--day", "--copilot-model", "--copilot-product",
        "--copilot-user", "--copilot-org", "--copilot-enterprise",
        "--copilot-cost-center",
    ):
        assert flag in help_proc.stdout, (flag, help_proc.stdout)

    # 2. Completion for --copilot-scope matches Go.
    comp = run_cli(binary, root, env, "__complete", "usage", "--copilot-scope", "")
    assert comp.returncode == 0, comp
    lines = [ln for ln in comp.stdout.splitlines() if not ln.startswith(":")]
    assert lines == ["user", "org", "enterprise"], comp.stdout

    # 3. OpenRouter flag validation.
    for args, expected in (
        (("-p", "term-llm", "--days", "7"), "--days and --daily require --provider openrouter"),
        (("-p", "term-llm", "--daily"), "--days and --daily require --provider openrouter"),
        (("-p", "openrouter", "--days", "0"), "--days must be between 1 and 3660"),
        (("-p", "openrouter", "--days", "3661"), "--days must be between 1 and 3660"),
        (("-p", "openrouter", "--days", "7", "--since", "20260101"), "--days cannot be combined with --since or --until"),
        (("-p", "openrouter", "--include-external"), "OpenRouter usage does not support --include-external"),
        (("-p", "openrouter", "--copilot-model", "gpt-5"), "Copilot usage flags require --provider copilot"),
    ):
        p = run_cli(binary, root, env, "usage", *args)
        assert p.returncode != 0, (args, p)
        assert expected in p.stderr, (args, expected, p.stderr)

    # 4. Copilot flag validation.
    for args, expected in (
        (("-p", "term-llm", "--copilot-scope", "org"), "Copilot usage flags require --provider copilot"),
        (("-p", "term-llm", "--year", "2026"), "Copilot usage flags require --provider copilot"),
        (("-p", "copilot", "--since", "20260101"), "instead of --since/--until"),
        (("-p", "copilot", "--copilot-scope", "invalid"), "unknown Copilot usage scope"),
        (("-p", "copilot", "--year", "-1"), "invalid --year"),
        (("-p", "copilot", "--month", "13"), "invalid --month"),
        (("-p", "copilot", "--day", "32"), "invalid --day"),
    ):
        p = run_cli(binary, root, env, "usage", *args)
        assert p.returncode != 0, (args, p)
        assert expected in p.stderr, (args, expected, p.stderr)

    # 5. Valid OpenRouter and Copilot flags pass validation and hit live-unavailable.
    for args in (
        ("-p", "openrouter", "--days", "7", "--daily"),
        ("-p", "copilot", "--copilot-scope", "org", "--copilot-entity", "acme",
         "--year", "2026", "--month", "3", "--day", "15",
         "--copilot-model", "gpt-5", "--copilot-product", "copilot",
         "--copilot-user", "alice", "--copilot-org", "acme",
         "--copilot-enterprise", "ent", "--copilot-cost-center", "cc-1"),
    ):
        p = run_cli(binary, root, env, "usage", *args)
        assert p.returncode != 0, (args, p)
        assert "live usage" in p.stderr.lower() and "unavailable" in p.stderr.lower(), (args, p.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="usage-flags-") as tmp:
        check(Path(sys.argv[1]), Path(tmp))
    print("OK: usage flags, completions, and validation")
