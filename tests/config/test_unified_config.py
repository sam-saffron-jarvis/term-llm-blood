#!/usr/bin/env python3
"""Cross-command unified YAML config tests: python3 -B tests/config/test_unified_config.py ./term-llm.

Exercises a single Go-format term-llm config.yaml across `config show`, `ask`,
`exec --print-only`, and `image` using only loopback synthetic fixtures and
temporary directories.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from image_driver import Image, PNG
from test_ask import (
    assistant_text_response,
    assistant_tool_call_response,
    mock_openai_server,
)
from test_exec import BEST, SUGGESTIONS


BINARY: Path | None = None
ASK_PROMPT = "synthetic unified config question"
ASK_REPLY = "synthetic unified config answer"
EXEC_PROMPT = "list synthetic fixture files"
IMAGE_PROMPT = "A blue square on white paper"
PROXY_TOKEN = "fake-test-only"
DISCOVERY_PATH = "/_proxy/client/v2/providers"


def mock_ollama_server(reply: str = ASK_REPLY, *, status: int = 200, error_body=None):
    """Serve both ask chat completions and exec suggest_commands over loopback."""

    def handler(_index, req):
        if status != 200 or error_body is not None:
            return (status, error_body if error_body is not None else {"error": {"message": "synthetic error"}})
        tools = (req.json_body or {}).get("tools") or []
        if any((t.get("function") or {}).get("name") == "suggest_commands" for t in tools):
            return (
                200,
                assistant_tool_call_response(
                    "call_unified_exec",
                    "suggest_commands",
                    {"suggestions": SUGGESTIONS},
                ),
            )
        return (200, assistant_text_response(reply))

    return mock_openai_server(handler)


class UnifiedConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-unified-config-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.home_config = self.home / ".config" / "term-llm" / "config.yaml"
        self.xdg_config = self.xdg / "term-llm" / "config.yaml"
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
            "TERM": "xterm-256color",
            "LC_ALL": "C.UTF-8",
            "TERM_LLM_NO_SPINNER": "1",
        }

    def write_config(self, path: Path, text: str, *, mode: int = 0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        path.chmod(mode)

    def cli(self, *args, env=None, text: bool = True):
        run_env = self.env if env is None else env
        return subprocess.run(
            [str(BINARY), *map(str, args)],
            cwd=self.root,
            env=run_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8" if text else None,
            timeout=10,
            check=False,
        )

    def unified_yaml(
        self,
        *,
        ollama_url: str,
        ollama_model: str,
        proxy_port: int,
        image_model: str,
        suggestions: int = 4,
        ask_instructions: str = "Keep answers concise and local.",
        exec_instructions: str = "Prefer POSIX sh commands.",
        proxy_token: str = PROXY_TOKEN,
        output_dir: str | None = None,
        extra_sections: str = "",
        block_providers: bool = False,
    ) -> str:
        providers_yaml = (
            "  providers:\n    - chatgpt\n"
            if block_providers
            else "  providers: [chatgpt]\n"
        )
        output_line = f'  output_dir: "{output_dir}"\n' if output_dir else ""
        return (
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            f'    model: "{ollama_model}"\n'
            f'    base_url: "{ollama_url}"\n'
            "exec:\n"
            f"  suggestions: {suggestions}\n"
            f'  instructions: "{exec_instructions}"\n'
            "ask:\n"
            f'  instructions: "{ask_instructions}"\n'
            "theme:\n"
            '  spinner: "#123456"\n'
            "proxy:\n"
            f'  url: "http://127.0.0.1:{proxy_port}"\n'
            f'  token: "{proxy_token}"\n'
            f"{providers_yaml}"
            "image:\n"
            "  provider: chatgpt\n"
            f"{output_line}"
            "  chatgpt:\n"
            f'    model: "{image_model}"\n'
            f"{extra_sections}"
        )

    def assert_config_show(self, *, root_flags=(), env=None, model: str, base_url: str, secrets=()):
        result = self.cli(*root_flags, "config", "show", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertTrue(result.stdout.strip())
        self.assertIn(model, result.stdout)
        self.assertIn(base_url, result.stdout)
        combined = result.stdout + result.stderr
        for secret in secrets:
            self.assertNotIn(secret, combined, "secret leaked by config show")
        return result.stdout

    def assert_ask_ok(
        self,
        ollama,
        model: str,
        *,
        root_flags=(),
        env=None,
        instructions: str | None = None,
        secrets=(),
    ):
        before = len(ollama.requests)
        result = self.cli(*root_flags, "ask", ASK_PROMPT, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Go plain-text ask commits the reply and a final spacer on Done.
        self.assertEqual(result.stdout, ASK_REPLY + "\n\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(ollama.errors, [])
        self.assertEqual(len(ollama.requests), before + 1)
        req = ollama.requests[-1]
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.path, "/v1/chat/completions")
        self.assertNotIn("authorization", req.headers)
        self.assertIsNone(req.json_error)
        self.assertEqual(req.json_body["model"], model)
        messages = req.json_body["messages"]
        self.assertTrue(any(m["role"] == "user" and ASK_PROMPT in m["content"] for m in messages))
        if instructions is not None:
            system = "\n".join(m["content"] for m in messages if m["role"] == "system")
            self.assertIn(instructions, system)
        combined = result.stdout + result.stderr
        for secret in secrets:
            self.assertNotIn(secret, combined, "secret leaked by ask")

    def assert_exec_ok(
        self,
        ollama,
        model: str,
        *,
        suggestions: int,
        instructions: str | None = None,
        root_flags=(),
        env=None,
        secrets=(),
    ):
        before = len(ollama.requests)
        result = self.cli(*root_flags, "exec", "--print-only", EXEC_PROMPT, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, BEST + "\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(ollama.errors, [])
        self.assertEqual(len(ollama.requests), before + 1)
        req = ollama.requests[-1]
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.path, "/v1/chat/completions")
        self.assertNotIn("authorization", req.headers)
        self.assertIsNone(req.json_error)
        self.assertEqual(req.json_body["model"], model)
        schema = req.json_body["tools"][0]["function"]["parameters"]["properties"]["suggestions"]
        self.assertEqual((schema["minItems"], schema["maxItems"]), (suggestions, suggestions))
        if instructions is not None:
            system = "\n".join(m["content"] for m in req.json_body["messages"] if m["role"] == "system")
            self.assertIn(instructions, system)
        combined = result.stdout + result.stderr
        for secret in secrets:
            self.assertNotIn(secret, combined, "secret leaked by exec")

    def assert_image_stdout_ok(
        self,
        proxy,
        model: str,
        *,
        root_flags=(),
        image_flags=(),
        env=None,
        secrets=(),
    ):
        before_gets = len(proxy.gets)
        before_posts = len(proxy.posts)
        result = self.cli(
            *root_flags,
            "image",
            *image_flags,
            "--no-display",
            "--no-clipboard",
            "--no-spinner",
            "-o",
            "-",
            IMAGE_PROMPT,
            env=env,
            text=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, PNG)
        self.assertEqual(len(proxy.gets), before_gets + 1)
        self.assertEqual(proxy.gets[-1], DISCOVERY_PATH)
        self.assertEqual(len(proxy.posts), before_posts + 1)
        self.assertEqual(proxy.posts[-1]["model"], model)
        self.assertEqual(proxy.posts[-1]["prompt"], IMAGE_PROMPT)
        self.assertEqual(proxy.headers[-1].get("authorization"), f"Bearer {PROXY_TOKEN}")
        combined = result.stdout + result.stderr
        for secret in (PROXY_TOKEN, *secrets):
            self.assertNotIn(secret.encode("utf-8"), combined, "secret leaked by image")

    def assert_failed_closed(self, result, *, secrets=()):
        self.assertGreater(result.returncode, 0, "expected non-zero CLI exit, not success or signal")
        if isinstance(result.stdout, bytes):
            self.assertEqual(result.stdout, b"")
            self.assertTrue(result.stderr.strip(), "missing error diagnostic")
            combined = result.stdout + result.stderr
            for secret in secrets:
                token = secret if isinstance(secret, bytes) else secret.encode("utf-8")
                self.assertNotIn(token, combined, "secret leaked in failure diagnostics")
        else:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr.strip(), "missing error diagnostic")
            combined = result.stdout + result.stderr
            for secret in secrets:
                token = secret.decode("utf-8") if isinstance(secret, bytes) else secret
                self.assertNotIn(token, combined, "secret leaked in failure diagnostics")

    def test_single_mixed_go_yaml_serves_config_show_ask_exec_and_image(self):
        openai_secret = "sk-synthetic-openai-secret-canary"
        out_dir = self.root / "generated-images"
        extra_sections = (
            "  openai:\n"
            f'    api_key: "{openai_secret}"\n'
            '    model: "gpt-5.4"\n'
        )
        with mock_ollama_server() as ollama, Image() as proxy:
            yaml = (
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                "    type: openai_compatible\n"
                '    model: "unified-local:27b"\n'
                f'    base_url: "http://127.0.0.1:{ollama.port}"\n'
                f"{extra_sections}"
                "exec:\n"
                "  suggestions: 4\n"
                '  instructions: "Prefer POSIX sh commands."\n'
                "ask:\n"
                '  instructions: "Keep answers concise and local."\n'
                "theme:\n"
                '  primary: "39"\n'
                '  spinner: "#123456"\n'
                "sessions:\n"
                "  enabled: false\n"
                "chat:\n"
                '  terminal_title: "off"\n'
                "tools:\n"
                "  enabled:\n"
                "    - read_file\n"
                "proxy:\n"
                f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                f'  token: "{PROXY_TOKEN}"\n'
                "  providers: [chatgpt]\n"
                "image:\n"
                "  provider: chatgpt\n"
                f'  output_dir: "{out_dir}"\n'
                "  chatgpt:\n"
                '    model: "gpt-image-2.5-sunburst"\n'
            )
            self.write_config(self.xdg_config, yaml)
            secrets = (PROXY_TOKEN, openai_secret)

            shown = self.assert_config_show(
                model="unified-local:27b",
                base_url=ollama.base_url,
                secrets=secrets,
            )
            self.assertRegex(shown, r"(?m)^ +suggestions: *4 *$")
            self.assertEqual(ollama.requests, [])
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

            self.assert_ask_ok(
                ollama,
                "unified-local:27b",
                instructions="Keep answers concise and local.",
                secrets=secrets,
            )
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

            self.assert_exec_ok(
                ollama,
                "unified-local:27b",
                suggestions=4,
                instructions="Prefer POSIX sh commands.",
                secrets=secrets,
            )
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

            ollama_count = len(ollama.requests)
            img = self.cli(
                "image",
                "--no-display",
                "--no-clipboard",
                "--no-spinner",
                IMAGE_PROMPT,
                text=False,
            )
            self.assertEqual(img.returncode, 0, img.stderr)
            self.assertEqual(img.stdout, b"")
            self.assertEqual(len(ollama.requests), ollama_count, "image must not contact Ollama")
            self.assertEqual(proxy.gets, [DISCOVERY_PATH])
            self.assertEqual(len(proxy.posts), 1)
            self.assertEqual(proxy.posts[0]["model"], "gpt-image-2.5-sunburst")
            self.assertEqual(proxy.headers[0].get("authorization"), f"Bearer {PROXY_TOKEN}")
            for secret in secrets:
                self.assertNotIn(secret.encode("utf-8"), img.stderr)
            saved_files = list(out_dir.glob("*.png"))
            self.assertEqual(len(saved_files), 1, f"expected one PNG in {out_dir}")
            self.assertEqual(saved_files[0].read_bytes(), PNG)

    def test_flow_style_and_block_scalars_shared_across_commands(self):
        with mock_ollama_server() as ollama, Image() as proxy:
            yaml = (
                "---\n"
                "default_provider: ollama\n"
                "providers: {\n"
                '  ollama: { model: "flow-ollama:v2", base_url: "http://127.0.0.1:'
                f'{ollama.port}" }}\n'
                "}\n"
                "exec:\n"
                "  suggestions: 5\n"
                "  instructions: >-\n"
                "    Prefer portable flags\n"
                "    with # literal hash.\n"
                "ask:\n"
                "  instructions: |-\n"
                "    Line one: keep # hash\n"
                '    Line two: "quoted" value\n'
                "chat:\n"
                "  instructions: |\n"
                "    Unrelated chat block scalar\n"
                "    must not leak into ask or break image.\n"
                'theme: { spinner: "#123456", primary: "39" }\n'
                "tools: { enabled: [read_file, grep] }\n"
                "proxy: { "
                f'url: "http://127.0.0.1:{proxy.server.server_port}", '
                f'token: "{PROXY_TOKEN}", '
                "providers: [chatgpt] }\n"
                'image: { provider: chatgpt, chatgpt: { model: "gpt-image-2.5-flow" } }\n'
            )
            self.write_config(self.xdg_config, yaml)

            shown = self.assert_config_show(
                model="flow-ollama:v2",
                base_url=ollama.base_url,
                secrets=(PROXY_TOKEN,),
            )
            self.assertRegex(shown, r"(?m)^ +suggestions: *5 *$")

            self.assert_ask_ok(
                ollama,
                "flow-ollama:v2",
                instructions='Line one: keep # hash\nLine two: "quoted" value',
                secrets=(PROXY_TOKEN,),
            )
            self.assert_exec_ok(
                ollama,
                "flow-ollama:v2",
                suggestions=5,
                instructions="Prefer portable flags with # literal hash.",
                secrets=(PROXY_TOKEN,),
            )
            self.assert_image_stdout_ok(proxy, "gpt-image-2.5-flow")

    def test_source_precedence_shared_across_config_show_ask_and_image(self):
        home_only_env = self.env.copy()
        del home_only_env["XDG_CONFIG_HOME"]
        env_path = self.root / "from env config.yaml"
        flag_path = self.root / "from flag config.yaml"
        env_override = dict(self.env, TERM_LLM_CONFIG=str(env_path))

        with (
            mock_ollama_server() as ollama_low,
            mock_ollama_server() as ollama_high,
            Image() as proxy_low,
            Image() as proxy_high,
        ):
            # 1. HOME fallback when XDG_CONFIG_HOME is unset (also exercises block-style proxy.providers).
            self.write_config(
                self.home_config,
                self.unified_yaml(
                    ollama_url=ollama_low.base_url,
                    ollama_model="model-home:1",
                    proxy_port=proxy_low.server.server_port,
                    image_model="gpt-image-home",
                    block_providers=True,
                ),
            )
            self.assert_config_show(
                env=home_only_env,
                model="model-home:1",
                base_url=ollama_low.base_url,
                secrets=(PROXY_TOKEN,),
            )
            self.assert_ask_ok(ollama_low, "model-home:1", env=home_only_env)
            self.assert_image_stdout_ok(proxy_low, "gpt-image-home", env=home_only_env)
            self.assertEqual(len(ollama_high.requests), 0)
            self.assertEqual(len(proxy_high.posts), 0)

            # 2. XDG_CONFIG_HOME precedes HOME for all commands.
            self.write_config(
                self.xdg_config,
                self.unified_yaml(
                    ollama_url=ollama_high.base_url,
                    ollama_model="model-xdg:2",
                    proxy_port=proxy_high.server.server_port,
                    image_model="gpt-image-xdg",
                ),
            )
            low_ollama_before = len(ollama_low.requests)
            low_proxy_before = len(proxy_low.posts)
            shown_xdg = self.assert_config_show(
                model="model-xdg:2",
                base_url=ollama_high.base_url,
                secrets=(PROXY_TOKEN,),
            )
            self.assertNotIn("model-home:1", shown_xdg)
            self.assert_ask_ok(ollama_high, "model-xdg:2")
            self.assert_image_stdout_ok(proxy_high, "gpt-image-xdg")
            self.assertEqual(len(ollama_low.requests), low_ollama_before)
            self.assertEqual(len(proxy_low.posts), low_proxy_before)

            # 3. TERM_LLM_CONFIG precedes automatic discovery (XDG and HOME).
            self.write_config(
                env_path,
                self.unified_yaml(
                    ollama_url=ollama_low.base_url,
                    ollama_model="model-env:3",
                    proxy_port=proxy_low.server.server_port,
                    image_model="gpt-image-env",
                ),
            )
            high_ollama_before = len(ollama_high.requests)
            high_proxy_before = len(proxy_high.posts)
            shown_env = self.assert_config_show(
                env=env_override,
                model="model-env:3",
                base_url=ollama_low.base_url,
                secrets=(PROXY_TOKEN,),
            )
            self.assertNotIn("model-xdg:2", shown_env)
            self.assert_ask_ok(ollama_low, "model-env:3", env=env_override)
            self.assert_image_stdout_ok(proxy_low, "gpt-image-env", env=env_override)
            self.assertEqual(len(ollama_high.requests), high_ollama_before)
            self.assertEqual(len(proxy_high.posts), high_proxy_before)

            # 4. --config <path> and --config=<path> precede TERM_LLM_CONFIG and auto-discovery.
            self.write_config(
                flag_path,
                self.unified_yaml(
                    ollama_url=ollama_high.base_url,
                    ollama_model="model-flag:4",
                    proxy_port=proxy_high.server.server_port,
                    image_model="gpt-image-flag",
                ),
            )
            for root_flags in (("--config", str(flag_path)), (f"--config={flag_path}",)):
                with self.subTest(root_flags=root_flags):
                    low_ollama_before = len(ollama_low.requests)
                    low_proxy_before = len(proxy_low.posts)
                    shown_flag = self.assert_config_show(
                        root_flags=root_flags,
                        env=env_override,
                        model="model-flag:4",
                        base_url=ollama_high.base_url,
                        secrets=(PROXY_TOKEN,),
                    )
                    self.assertNotIn("model-env:3", shown_flag)
                    self.assert_ask_ok(
                        ollama_high,
                        "model-flag:4",
                        root_flags=root_flags,
                        env=env_override,
                    )
                    self.assert_image_stdout_ok(
                        proxy_high,
                        "gpt-image-flag",
                        root_flags=root_flags,
                        env=env_override,
                    )
                    self.assertEqual(len(ollama_low.requests), low_ollama_before)
                    self.assertEqual(len(proxy_low.posts), low_proxy_before)

    def test_missing_explicit_config_never_falls_back_for_any_command(self):
        missing = self.root / "missing-unified.yaml"
        with mock_ollama_server() as ollama, Image() as proxy:
            valid = self.unified_yaml(
                ollama_url=ollama.base_url,
                ollama_model="auto-should-not-load:1",
                proxy_port=proxy.server.server_port,
                image_model="gpt-image-auto",
            )
            self.write_config(self.xdg_config, valid)
            self.write_config(self.home_config, valid)

            for root_flags, env in (
                (("--config", str(missing)), self.env),
                ((f"--config={missing}",), self.env),
                ((), dict(self.env, TERM_LLM_CONFIG=str(missing))),
            ):
                with self.subTest(root_flags=root_flags):
                    self.assert_failed_closed(self.cli(*root_flags, "config", "show", env=env))
                    self.assert_failed_closed(self.cli(*root_flags, "ask", ASK_PROMPT, env=env))
                    self.assert_failed_closed(
                        self.cli(*root_flags, "exec", "--print-only", EXEC_PROMPT, env=env)
                    )
                    self.assert_failed_closed(
                        self.cli(
                            *root_flags,
                            "image",
                            "--no-display",
                            "--no-clipboard",
                            "--no-spinner",
                            "-o",
                            "-",
                            IMAGE_PROMPT,
                            env=env,
                            text=False,
                        )
                    )
            self.assertEqual(ollama.requests, [])
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])
            self.assertFalse(missing.exists())

    def test_ask_and_config_show_do_not_require_image_credentials(self):
        with mock_ollama_server() as ollama, Image() as proxy:
            cases = {
                "ollama only": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "  ollama:\n"
                    '    model: "ask-only:1"\n'
                    f'    base_url: "{ollama.base_url}"\n'
                    "theme:\n"
                    '  spinner: "#123456"\n'
                ),
                "image section without proxy": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "  ollama:\n"
                    '    model: "ask-only:1"\n'
                    f'    base_url: "{ollama.base_url}"\n'
                    "image:\n"
                    "  provider: chatgpt\n"
                    "  chatgpt:\n"
                    '    model: "gpt-image-2.5-sunburst"\n'
                ),
                "proxy section without token": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "  ollama:\n"
                    '    model: "ask-only:1"\n'
                    f'    base_url: "{ollama.base_url}"\n'
                    "proxy:\n"
                    f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                    "  providers: [chatgpt]\n"
                ),
            }
            for label, yaml in cases.items():
                with self.subTest(case=label):
                    self.write_config(self.xdg_config, yaml)
                    self.assert_config_show(model="ask-only:1", base_url=ollama.base_url)
                    self.assert_ask_ok(ollama, "ask-only:1")
                    self.assert_exec_ok(ollama, "ask-only:1", suggestions=3)
                    img = self.cli(
                        "image",
                        "--no-display",
                        "--no-clipboard",
                        "--no-spinner",
                        "-o",
                        "-",
                        IMAGE_PROMPT,
                        text=False,
                    )
                    self.assert_failed_closed(img)
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

    def test_redaction_of_secrets_and_malformed_configs_across_commands(self):
        openai_secret = "sk-synthetic-openai-secret-canary"
        anthropic_secret = "sk-ant-synthetic-secret-canary"
        url_secret = "synthetic-url-userinfo-secret"
        bad_token = "synthetic-proxy-secret-token"

        with mock_ollama_server() as ollama, Image() as proxy:
            # Valid unified config: debug image output, config show, and ask must redact all secrets.
            yaml = (
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                '    model: "redact-local:1"\n'
                f'    base_url: "{ollama.base_url}"\n'
                "  openai:\n"
                f'    api_key: "{openai_secret}"\n'
                "  anthropic:\n"
                f'    api_key: "{anthropic_secret}"\n'
                "proxy:\n"
                f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                f'  token: "{PROXY_TOKEN}"\n'
                "  providers: [chatgpt]\n"
                "image:\n"
                "  provider: chatgpt\n"
                "  chatgpt:\n"
                '    model: "gpt-image-2.5-flare"\n'
            )
            self.write_config(self.xdg_config, yaml)
            secrets = (PROXY_TOKEN, openai_secret, anthropic_secret)
            self.assert_config_show(model="redact-local:1", base_url=ollama.base_url, secrets=secrets)
            self.assert_ask_ok(ollama, "redact-local:1", secrets=secrets)
            self.assert_image_stdout_ok(
                proxy,
                "gpt-image-2.5-flare",
                image_flags=("--debug",),
                secrets=(openai_secret, anthropic_secret),
            )

            # Credential-bearing Ollama base_url must fail closed without leaking credentials.
            bad_url_yaml = self.unified_yaml(
                ollama_url=f"http://user:{url_secret}@127.0.0.1:{ollama.port}/v1",
                ollama_model="redact-local:1",
                proxy_port=proxy.server.server_port,
                image_model="gpt-image-2.5-flare",
                proxy_token=bad_token,
            )
            self.write_config(self.xdg_config, bad_url_yaml)
            ollama_before = len(ollama.requests)
            proxy_before = len(proxy.posts)
            for args in (("config", "show"), ("ask", ASK_PROMPT)):
                self.assert_failed_closed(
                    self.cli(*args),
                    secrets=(url_secret, bad_token),
                )
            self.assertEqual(len(ollama.requests), ollama_before)
            self.assertEqual(len(proxy.posts), proxy_before)

    def test_malformed_yaml_fails_closed_before_network_for_all_commands(self):
        canary = "synthetic-malformed-canary-secret"
        with mock_ollama_server() as ollama, Image() as proxy:
            syntax_cases = {
                "unterminated quote in ask": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "  ollama:\n"
                    f'    base_url: "{ollama.base_url}"\n'
                    f'ask:\n  instructions: "{canary}\n'
                    "proxy:\n"
                    f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                    f'  token: "{PROXY_TOKEN}"\n'
                    "  providers: [chatgpt]\n"
                ),
                "unclosed flow sequence in proxy": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "  ollama:\n"
                    f'    base_url: "{ollama.base_url}"\n'
                    "proxy:\n"
                    f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                    f'  token: "{canary}"\n'
                    "  providers: [chatgpt\n"
                ),
                "tab indentation at mapping key": (
                    "default_provider: ollama\n"
                    "providers:\n"
                    "\tollama:\n"
                    f'    model: "{canary}"\n'
                    f'    base_url: "{ollama.base_url}"\n'
                    "proxy:\n"
                    f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                    f'  token: "{PROXY_TOKEN}"\n'
                    "  providers: [chatgpt]\n"
                ),
            }
            for label, yaml in syntax_cases.items():
                with self.subTest(case=label):
                    self.write_config(self.xdg_config, yaml)
                    secrets = (canary, PROXY_TOKEN)
                    self.assert_failed_closed(self.cli("config", "show"), secrets=secrets)
                    self.assert_failed_closed(self.cli("ask", ASK_PROMPT), secrets=secrets)
                    self.assert_failed_closed(
                        self.cli("exec", "--print-only", EXEC_PROMPT),
                        secrets=secrets,
                    )
                    self.assert_failed_closed(
                        self.cli(
                            "image",
                            "--no-display",
                            "--no-clipboard",
                            "--no-spinner",
                            "-o",
                            "-",
                            IMAGE_PROMPT,
                            text=False,
                        ),
                        secrets=secrets,
                    )

            # Domain-invalid Ollama/exec settings must also fail closed without leaking values or hitting Ollama.
            domain_cases = {
                "duplicate exec suggestions": (
                    self.unified_yaml(
                        ollama_url=ollama.base_url,
                        ollama_model="bad-domain:1",
                        proxy_port=proxy.server.server_port,
                        image_model="gpt-image-2.5-flare",
                    ).replace("  suggestions: 4\n", f"  suggestions: 4\n  suggestions: 5\n")
                ),
                "suggestions out of range": (
                    self.unified_yaml(
                        ollama_url=ollama.base_url,
                        ollama_model="bad-domain:1",
                        proxy_port=proxy.server.server_port,
                        image_model="gpt-image-2.5-flare",
                        suggestions=25,
                    )
                ),
                "non-integer suggestions": (
                    self.unified_yaml(
                        ollama_url=ollama.base_url,
                        ollama_model="bad-domain:1",
                        proxy_port=proxy.server.server_port,
                        image_model="gpt-image-2.5-flare",
                    ).replace("  suggestions: 4\n", f"  suggestions: {canary}\n")
                ),
            }
            for label, yaml in domain_cases.items():
                with self.subTest(case=label):
                    self.write_config(self.xdg_config, yaml)
                    secrets = (canary, PROXY_TOKEN)
                    self.assert_failed_closed(self.cli("config", "show"), secrets=secrets)
                    self.assert_failed_closed(self.cli("ask", ASK_PROMPT), secrets=secrets)
                    self.assert_failed_closed(
                        self.cli("exec", "--print-only", EXEC_PROMPT),
                        secrets=secrets,
                    )

            self.assertEqual(ollama.requests, [])
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

    def test_runtime_failure_never_replays_and_stays_isolated(self):
        ollama_error = "synthetic ollama backend failure"
        proxy_canary = "synthetic-proxy-upstream-body"
        sentinel = b"existing-unified-output-must-survive"
        existing = self.root / "keep.png"
        existing.write_bytes(sentinel)

        with (
            mock_ollama_server(
                status=500,
                error_body={"error": {"message": ollama_error}},
            ) as ollama,
            Image() as proxy,
        ):
            proxy.status = 500
            proxy.raw = json.dumps(
                {"error": {"message": f"{proxy_canary} {PROXY_TOKEN}"}}
            ).encode("utf-8")

            self.write_config(
                self.xdg_config,
                self.unified_yaml(
                    ollama_url=ollama.base_url,
                    ollama_model="fail-once:1",
                    proxy_port=proxy.server.server_port,
                    image_model="gpt-image-2.5-flare",
                ),
            )

            ask_res = self.cli("ask", ASK_PROMPT)
            self.assert_failed_closed(ask_res, secrets=(PROXY_TOKEN,))
            self.assertEqual(len(ollama.requests), 1, "failed ask must never replay")
            self.assertNotIn("authorization", ollama.requests[0].headers)
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

            exec_res = self.cli("exec", "--print-only", EXEC_PROMPT)
            self.assert_failed_closed(exec_res, secrets=(PROXY_TOKEN,))
            self.assertEqual(len(ollama.requests), 2, "failed exec must never replay")
            self.assertNotIn("authorization", ollama.requests[1].headers)
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])

            img_res = self.cli(
                "image",
                "--no-display",
                "--no-clipboard",
                "--no-spinner",
                "-o",
                str(existing),
                IMAGE_PROMPT,
                text=False,
            )
            self.assert_failed_closed(img_res, secrets=(PROXY_TOKEN, proxy_canary))
            self.assertEqual(len(proxy.posts), 1, "failed image must never replay")
            self.assertEqual(len(ollama.requests), 2, "failed image must not contact Ollama")
            self.assertEqual(existing.read_bytes(), sentinel, "failed image modified existing file")

    def test_config_show_round_trip_preserves_ask_without_leaking_proxy(self):
        with mock_ollama_server() as ollama, Image() as proxy:
            yaml = (
                "default_provider: ollama\n"
                "providers:\n"
                "  ollama:\n"
                '    model: "roundtrip-model:3"\n'
                f'    base_url: "http://127.0.0.1:{ollama.port}"\n'
                "exec:\n"
                "  suggestions: 6\n"
                "  instructions: |-\n"
                "    Keep # hash and : colon.\n"
                "ask:\n"
                "  instructions: |-\n"
                "    Ask line 1: # keep\n"
                "    Ask line 2: literal\n"
                "theme:\n"
                '  spinner: "#123456"\n'
                "proxy:\n"
                f'  url: "http://127.0.0.1:{proxy.server.server_port}"\n'
                f'  token: "{PROXY_TOKEN}"\n'
                "  providers: [chatgpt]\n"
                "image:\n"
                "  provider: chatgpt\n"
                "  chatgpt:\n"
                '    model: "gpt-image-2.5-sunburst"\n'
            )
            self.write_config(self.xdg_config, yaml)
            shown = self.assert_config_show(
                model="roundtrip-model:3",
                base_url=ollama.base_url,
                secrets=(PROXY_TOKEN,),
            )

            round_trip = self.root / "roundtrip.yaml"
            self.write_config(round_trip, shown)
            flags = ("--config", str(round_trip))

            self.assert_config_show(
                root_flags=flags,
                model="roundtrip-model:3",
                base_url=ollama.base_url,
                secrets=(PROXY_TOKEN,),
            )
            self.assert_ask_ok(
                ollama,
                "roundtrip-model:3",
                root_flags=flags,
                instructions="Ask line 1: # keep\nAsk line 2: literal",
                secrets=(PROXY_TOKEN,),
            )
            # Reloading redacted `config show` output must not grant image proxy access.
            img = self.cli(
                *flags,
                "image",
                "--no-display",
                "--no-clipboard",
                "--no-spinner",
                "-o",
                "-",
                IMAGE_PROMPT,
                text=False,
            )
            self.assert_failed_closed(img, secrets=(PROXY_TOKEN,))
            self.assertEqual(proxy.gets, [])
            self.assertEqual(proxy.posts, [])


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv[1]).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    # Keep argv[1] intact in case any imported test helper inspects sys.argv[1].
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
