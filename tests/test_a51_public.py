#!/usr/bin/env python3
"""Public config editing must not expose or modify unrelated YAML data."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
BODY = b"A51_PRIVATE_BODY_81cf"
ARG = "A51_UNSAFE_ARGUMENT_73ad"
PATH = "A51_PRIVATE_PATH_098f"
FIXTURE = (
    b'# preserve this comment\n'
    b'default_provider: fixture\n'
    b'chat: {model: old/model, temperature: 1.00}\n'
    b'providers:\n'
    b'  fixture:\n'
    b'    model: old/provider-model\n'
    b'    api_key: "' + BODY + b'" # opaque\n'
    b'    base_url: https://example.invalid/' + BODY + b'\n'
    b'unknown_section:\n'
    b'  nested: [false, {private: ' + BODY + b', number: 003}]\n'
    b'  ' + ARG.encode() + b': ' + BODY + b'\n'
)


class PublicConfigTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="blood-a51-public-", dir="/tmp")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.env = {
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            private = self.root / var.lower()
            private.mkdir(mode=0o700)
            self.env[var] = str(private)
        self.config = self.root / (PATH + ".yaml")
        self.seed(FIXTURE)

    def seed(self, body):
        self.config.write_bytes(body)
        self.config.chmod(0o600)

    def cli(self, *args):
        result = subprocess.run(
            [str(BINARY), "--config", str(self.config), "config", *args],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5,
        )
        for marker in (BODY, ARG.encode(), PATH.encode()):
            self.assertTrue(marker not in result.stdout + result.stderr,
                            "CLI disclosed private configuration or rejected input")
        return result

    def identity(self):
        st = self.config.stat()
        return st.st_dev, st.st_ino, st.st_mode, st.st_mtime_ns

    def rejected(self, *args):
        before = self.config.read_bytes()
        identity = self.identity()
        result = self.cli(*args)
        self.assertGreater(result.returncode, 0, "command succeeded or crashed")
        self.assertEqual(result.stdout, b"", "rejected command wrote to stdout")
        self.assertTrue(result.stderr.strip(), "missing error diagnostic")
        self.assertTrue(self.config.read_bytes() == before, "rejected command changed file bytes")
        self.assertEqual(self.identity(), identity, "rejected command modified or replaced file")

    def success(self, expected, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, "valid command failed")
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.stderr, b"")

    def test_public_edit_preserves_unrelated_fields_without_disclosure(self):
        self.success(b"old/model\n", "get", "chat.model")
        self.success(b"old/provider-model\n", "get", "providers.fixture.model")
        self.success(b"chat.model = 0012\n", "set", "chat.model", "0012")
        self.success(b"0012\n", "get", "chat.model")
        self.assertTrue(
            self.config.read_bytes() == FIXTURE.replace(b"old/model", b'"0012"', 1),
            "scalar edit changed unrelated YAML bytes",
        )

    def test_hidden_existing_and_unknown_paths_are_not_editable_or_readable(self):
        for key in (
            "providers.fixture.api_key", "providers.fixture.base_url",
            "chat.temperature", "unknown_section." + ARG,
            "chat." + ARG, "Default_Provider", "Chat.model", "providers.fixture",
            "providers..model", "providers.fixture.model.extra", "providers.fixture!.model",
            "providers." + "a" * 129 + ".model",
        ):
            with self.subTest(key=key):
                self.rejected("get", key)
                self.rejected("set", key, ARG)
        self.rejected("set", "embed.model", ARG)

    def test_policy_paths_are_not_public_settings(self):
        policy = (
            b"approval: {default_mode: prompt}\n"
            b"ask: {max_turns: 2, approval_mode: prompt}\n"
            b"chat: {approval_mode: prompt}\n"
            b"exec: {approval_mode: prompt}\n"
            b"edit: {approval_mode: prompt}\n"
            b"loop: {approval_mode: prompt}\n"
            b"serve: {approval_mode: prompt, mcp: {approval_mode: prompt}}\n"
            b"guardian: {policy_path: /synthetic/" + BODY + b"}\n"
            b"mcp: {servers: {fixture: {agents: [" + BODY + b"]}}}\n"
        )
        self.seed(policy)
        for key in (
            "approval.default_mode", "ask.approval_mode", "chat.approval_mode",
            "exec.approval_mode", "edit.approval_mode", "loop.approval_mode",
            "serve.approval_mode", "serve.mcp.approval_mode", "guardian.policy_path",
            "mcp.servers.fixture.agents",
        ):
            with self.subTest(key=key):
                self.rejected("get", key)
                self.rejected("set", key, "prompt")
        self.success(b"ask.max_turns = 7\n", "set", "ask.max_turns", "7")
        self.assertTrue(
            self.config.read_bytes() == policy.replace(b"max_turns: 2", b"max_turns: 7", 1),
            "public edit changed unrelated policy bytes",
        )

    def test_invalid_or_missing_stored_values_and_branch_conflicts(self):
        self.rejected("get", "ask.max_turns")
        for key, data in (
            ("chat.model", b"chat: {model: null}\n"),
            ("chat.model", b"chat: {model: ~}\n"),
            ("chat.model", b"chat: {model: {private: " + BODY + b"}}\n"),
            ("chat.model", b"chat: {model: [" + BODY + b"]}\n"),
            ("chat.model", b"chat: {model: \"\"}\n"),
            ("chat.model", b"chat: {model: https://example.invalid/" + BODY + b"}\n"),
            ("exec.suggestions", b"exec: {suggestions: 01}\n"),
            ("exec.suggestions", b"exec: {suggestions: 21}\n"),
            ("ask.max_turns", b"ask: {max_turns: 2147483648}\n"),
            ("sessions.enabled", b"sessions: {enabled: True}\n"),
        ):
            with self.subTest(key=key):
                self.seed(data)
                self.rejected("get", key)
        for data in (
            b"chat: {model: {private: " + BODY + b"}}\n",
            b"chat: {model: [" + BODY + b"]}\n",
            b"chat: " + BODY + b"\n",
        ):
            self.seed(data)
            self.rejected("set", "chat.model", "valid-id")
        self.seed(FIXTURE)
        for key, value in (
            ("chat.model", ""),
            ("chat.model", f"https://example.invalid/{ARG}"),
            ("chat.model", f"${{{ARG}}}"),
            ("chat.model", f"model {ARG}"),
            ("chat.model", f"model\\{ARG}"),
            ("chat.model", f"model\x1b{ARG}"),
            ("chat.model", "-fixture"),
            ("chat.model", ARG.ljust(257, "a")),
            ("exec.suggestions", "0"),
            ("exec.suggestions", "21"),
            ("ask.max_turns", "2147483648"),
            ("chat.max_turns", "01"),
            ("chat.max_turns", "-1"),
            ("sessions.enabled", "True"),
        ):
            with self.subTest(key=key, value=value):
                self.rejected("set", key, value)

    def test_invalid_documents_neither_return_public_values_nor_accept_edits(self):
        for kind, tail in (
            ("unclosed flow", b"private: [" + BODY + b"\n"),
            ("duplicate nested decoded key", b'private: [{name: ' + BODY + b', "na\\u006de": other}]\n'),
            ("duplicate target key", b"default_provider: " + BODY + b"\n"),
            ("anchor", b"private: &" + BODY + b" item\n"),
            ("alias", b"private: *" + BODY + b"\n"),
            ("merge", b"private: {<<: {name: " + BODY + b"}}\n"),
            ("custom tag", b"private: !" + BODY + b" item\n"),
            ("complex key", b"private: {? [" + BODY + b"] : item}\n"),
            ("multiple documents", b"---\nprivate: " + BODY + b"\n"),
            ("invalid UTF-8", b"private: " + BODY + b"\xff\n"),
            ("NUL", b"private: " + BODY + b"\x00\n"),
            ("oversized", b"# " + BODY + b" " + b"x" * (1024 * 1024) + b"\n"),
        ):
            with self.subTest(kind=kind):
                self.seed(FIXTURE + tail)
                self.rejected("get", "default_provider")
                self.rejected("set", "default_provider", "new-fixture")
        for data in (b"- " + BODY + b"\n", BODY + b"\n"):
            self.seed(data)
            self.rejected("get", "default_provider")
            self.rejected("set", "default_provider", "new-fixture")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    BINARY = Path(sys.argv.pop())
    unittest.main()
