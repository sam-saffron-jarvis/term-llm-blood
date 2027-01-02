#!/usr/bin/env python3
"""Config CLI help, operand counts and read-only failures."""
import subprocess
import sys
import tempfile
from pathlib import Path


MARKER = "cli-opaque-fixture-marker"
DOCUMENT = b"""# cli-opaque-fixture-marker
exec: {suggestions: [3], provider: openai}
chat: {max_turns: null, model: {name: local}}
ask: {model: }
sessions: {enabled: true}
"""


def check(binary):
    with tempfile.TemporaryDirectory(prefix="cli-") as scratch:
        root = Path(scratch)
        home, xdg, tmp = (root / name for name in ("home", "xdg", "tmp"))
        for directory in home, xdg, tmp:
            directory.mkdir()
        config = root / f"{MARKER}.yaml"
        config.write_bytes(DOCUMENT)
        config.chmod(0o600)
        malformed = root / "malformed.yaml"
        malformed.write_text(f"default_provider: [{MARKER}\n", encoding="utf-8")
        malformed.chmod(0o600)
        missing = root / "missing.yaml"
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "TMPDIR": str(tmp),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

        def cli(*args, path=config):
            return subprocess.run(
                [str(binary), "--config", str(path), "config", *args],
                cwd=root, env=env, capture_output=True, text=True, timeout=5,
            )

        def bad(*args, path=config, usage=False):
            result = cli(*args, path=path)
            assert result.returncode > 0, result
            assert result.stdout == "" and result.stderr.strip(), result
            for private in (MARKER, str(root), path.name):
                assert private not in result.stderr, result
            if usage:
                self_expected = {"path": 0, "get": 1, "set": 2}[args[0]]
                assert result.stderr == f"Error: accepts {self_expected} arg(s), received {len(args) - 1}\n", result

        before = config.stat()

        # Help must work even with a broken selected config, without reading it.
        help_result = cli("--help", path=malformed)
        assert help_result.returncode == 0 and help_result.stderr == "", help_result
        for verb, operands in (("path", ()), ("get", ("key",)), ("set", ("key", "value"))):
            assert f"\n  {verb} " in help_result.stdout, help_result
            for flag in ("--help", "-h"):
                result = cli(verb, flag, path=malformed)
                assert result.returncode == 0 and result.stderr == "", result
                assert f"config {verb}" in result.stdout, result
                for operand in operands:
                    assert operand in result.stdout.lower(), result
        trailing_help = cli("set", "sessions.enabled", "false", "--help")
        assert trailing_help.returncode == 0 and trailing_help.stderr == "", trailing_help
        assert "config set" in trailing_help.stdout, trailing_help
        bad("get", "--", "--help")  # The option terminator suppresses help.

        for args in (
            ("get",),
            ("get", "sessions.enabled", MARKER),
            ("set",),
            ("set", "sessions.enabled"),
            ("set", "sessions.enabled", "false", MARKER),
        ):
            bad(*args, usage=True)
        # As in Go, `config path` ignores extra arguments.
        plain = cli("path")
        extra = cli("path", "operand")
        assert plain.returncode == 0 and (extra.returncode, extra.stdout, extra.stderr) == (0, plain.stdout, ""), extra

        # Valid reads from this document distinguish bad leaves from a rejected fixture.
        for key, value in (("exec.provider", "openai"), ("sessions.enabled", "true")):
            result = cli("get", key)
            assert (result.returncode, result.stdout, result.stderr) == (0, value + "\n", ""), result
        for key in (
            "exec.suggestions",  # sequence
            "chat.model",        # mapping
            "chat.max_turns",    # explicit null
            "ask.model",         # implicit null
            "default_provider",  # absent (must not return the effective default)
        ):
            bad("get", key)
        bad("get", "default_provider", path=missing)
        bad("get", "default_provider", path=malformed)

        assert config.read_bytes() == DOCUMENT
        after = config.stat()
        assert (after.st_ino, after.st_mode, after.st_mtime_ns) == (
            before.st_ino, before.st_mode, before.st_mtime_ns,
        ), "Help, reads and usage errors must not rewrite the config"
        assert not missing.exists()


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
