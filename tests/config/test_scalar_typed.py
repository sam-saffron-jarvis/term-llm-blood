#!/usr/bin/env python3
"""A51 typed scalar round trips and non-disclosing rejection checks."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


class Fixture:
    def __init__(self, binary, root):
        self.binary = binary
        self.root = root
        self.config = root / "types.yaml"
        self.env = {
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "xdg"),
            "TMPDIR": str(root),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        Path(self.env["HOME"]).mkdir(mode=0o700)
        Path(self.env["XDG_CONFIG_HOME"]).mkdir(mode=0o700)
        self.config.touch(mode=0o600)

    def cli(self, *args):
        return subprocess.run(
            [str(self.binary), "--config", str(self.config), "config", *args],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5,
        )

    def success(self, expected, *args):
        result = self.cli(*args)
        assert result.returncode == 0, (args, result)
        assert result.stderr == b"", (args, result.stderr)
        assert result.stdout == (expected + "\n").encode(), (args, result.stdout)

    def refused(self, *args, hidden=()):
        before = self.config.read_bytes()
        result = self.cli(*args)
        assert result.returncode != 0, (args, result)
        assert result.stdout == b"", (args, result.stdout)
        assert result.stderr.strip(), (args, "missing diagnostic")
        for value in (str(self.config), *hidden):
            assert value.encode() not in result.stderr, (args, result.stderr)
        assert self.config.read_bytes() == before, (args, "file changed on refusal")


def round_trips(fixture):
    # Existing leaf spans make the exact spelling of each replacement observable.
    data = (b'# typed fixture\n'
            b'default_provider: original # keep this comment\n'
            b'exec: {suggestions: 9, model: old-exec}\n'
            b'ask: {max_turns: 7, provider: old-ask}\n'
            b'chat:\n  max_turns: 6\n  model: old-chat\n'
            b'sessions: {enabled: false}\n'
            b'providers: {local_1: {model: old-provider}}\n'
            b'unrelated: [0012, "false"]\n')
    fixture.config.write_bytes(data)
    for key, original, values, quoted in (
        ("default_provider", "original", ("a", "a" * 256), True),
        ("exec.suggestions", "9", ("1", "20"), False),
        ("ask.max_turns", "7", ("0", "2147483647"), False),
        ("chat.max_turns", "6", ("0", "2147483647"), False),
        ("sessions.enabled", "false", ("true", "false"), False),
        ("exec.model", "old-exec", ("false", "0012"), True),
        ("ask.provider", "old-ask", ("Local_1",), True),
        ("chat.model", "old-chat", ("org/model.v1:tag+part@rev_2-rc",), True),
        ("providers.local_1.model", "old-provider", ("0012",), True),
    ):
        leaf = key.rsplit(".", 1)[-1] + ": "
        # Address the full line for values shared by another leaf, e.g. max_turns.
        if key == "ask.max_turns":
            leaf = "ask: {" + leaf
        elif key == "chat.max_turns":
            leaf = "chat:\n  " + leaf
        for value in values:
            fixture.success(f"{key} = {value}", "set", key, value)
            next_scalar = f'"{value}"' if quoted else value
            old_span = (leaf + original).encode()
            assert data.count(old_span) == 1, (key, old_span)
            data = data.replace(old_span, (leaf + next_scalar).encode(), 1)
            assert fixture.config.read_bytes() == data, (key, value, fixture.config.read_bytes())
            fixture.success(value, "get", key)
            original = next_scalar


def invalid_sets(fixture):
    for key, rejected in (
        ("exec.suggestions", ("0", "21", "01", "+1", "1.0", "1e1", "987654321987654321")),
        ("ask.max_turns", ("-1", "2147483648", "00", "+0", "1.0", "987654321987654321")),
        ("chat.max_turns", ("-1", "2147483648", "0002", "2e1")),
        ("sessions.enabled", ("True", "FALSE", "yes", "0", "a51-invalid-bool")),
        ("default_provider", ("", "a" * 257, "-a51-leading-dash", "a51 with space")),
        ("chat.model", ("a51://endpoint", "${A51_INTERPOLATION}", "a51\\backslash",
                        "a51\twith-tab", "a51\nwith-newline", "a51-étude")),
    ):
        for value in rejected:
            # Check recognizable values directly; very short inputs (0, 1, etc.)
            # could be part of an unrelated static diagnostic such as a range.
            hidden = (value,) if len(value) >= 8 else ()
            fixture.refused("set", key, value, hidden=hidden)


def invalid_gets(fixture):
    for key, body, marker in (
        ("default_provider", b'default_provider: "a51 invalid provider"\n', "a51 invalid provider"),
        ("default_provider", b'default_provider: null\n', None),
        ("exec.suggestions", b'exec: {suggestions: 21}\n', None),
        ("ask.max_turns", b'ask: {max_turns: 999999999999}\n', "999999999999"),
        ("chat.max_turns", b'chat: {max_turns: 000000008}\n', "000000008"),
        ("sessions.enabled", b'sessions: {enabled: a51-invalid-bool}\n', "a51-invalid-bool"),
    ):
        fixture.config.write_bytes(body)
        fixture.refused("get", key, hidden=(marker,) if marker else ())


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: python3 -B tests/config/test_scalar_typed.py /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="a51-typed-", dir="/tmp") as tmp:
        fixture = Fixture(Path(sys.argv[1]), Path(tmp))
        round_trips(fixture)
        invalid_sets(fixture)
        invalid_gets(fixture)
    print("A51 typed scalar configuration checks passed")


if __name__ == "__main__":
    main()
