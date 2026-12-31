"""Updating a stored scalar leaves every other byte of the YAML alone."""

from pathlib import Path
import subprocess
import sys
import tempfile


def check(binary):
    binary = Path(binary).resolve()
    with tempfile.TemporaryDirectory(prefix="a51-preserve-", dir="/tmp") as scratch:
        root = Path(scratch)
        home, xdg, tmp = (root / name for name in ("home", "xdg", "tmp"))
        for directory in (home, xdg, tmp):
            directory.mkdir(mode=0o700)
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "TMPDIR": str(tmp),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

        def exercise(name, key, old, new, before, after):
            config = root / name
            config.write_bytes(before)
            config.chmod(0o600)

            def run(*args):
                result = subprocess.run(
                    [str(binary), f"--config={config}", "config", *args],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=5,
                )
                assert result.returncode == 0, (name, args, result)
                assert result.stderr == b"", (name, args, result.stderr)
                return result.stdout

            assert run("get", key) == f"{old}\n".encode("ascii"), name
            assert config.read_bytes() == before, (name, "get changed file")
            assert run("set", key, new) == f"{key} = {new}\n".encode("ascii"), name
            actual = config.read_bytes()
            assert actual == after, (name, "set changed bytes outside the scalar or encoded it incorrectly", after, actual)
            assert run("get", key) == f"{new}\n".encode("ascii"), name
            assert config.read_bytes() == after, (name, "get changed edited file")

        prefix = (
            "# Préface 🧪 with trailing spaces  \r\n"
            "labels:\r\n"
            "  - name: '雪 🚀' # sequence comment\r\n"
            "    options:\r\n"
            "      - [10, 020, 'old-model']\r\n"
            "\r\n"
            "providers:\r\n"
            "    local-fixture:\r\n"
            "        \"model\":  "
        ).encode("utf-8")
        suffix = (
            "  # target comment 🧵  \r\n"
            "        notes: |\r\n"
            "          Keep this # as text.\r\n"
            "    other-fixture: {model: 'old-model'}\r\n"
            "# final comment\r\n"
        ).encode("utf-8")
        exercise(
            "block.yaml",
            "providers.local-fixture.model",
            "old-model",
            "0012",
            prefix + b"'old-model'" + suffix,
            prefix + b'"0012"' + suffix,
        )

        # The flow scalar follows a multibyte character on the same line and
        # is surrounded by delimiter whitespace that must survive the edit.
        prefix = "{labels: ['é 🧪', 7], chat: {max_turns:   ".encode("utf-8")
        suffix = b"  , model: 'chat-fixture'}, ask: {max_turns: 7}} # no trailing newline"
        exercise(
            "flow.yaml",
            "chat.max_turns",
            "7",
            "31",
            prefix + b"7" + suffix,
            prefix + b"31" + suffix,
        )


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: A51 scalar edits preserve surrounding block and flow YAML bytes")
