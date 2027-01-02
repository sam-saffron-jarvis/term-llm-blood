#!/usr/bin/env python3
"""Shell completion checks: python3 -B tests/cli/test_completion.py ./term-llm [-v].

The expected provider and config choices are Go term-llm's output for the same
input with no credentials, network or saved model catalogs.
"""

import http.server
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

BINARY = None
DEFAULT, ERROR, NO_FILE, OPEN, EXT, DIRS = 0, 1, 4, 6, 8, 16

CONFIG = """\
default_provider: anthropic
providers:
  an2: {type: anthropic}
  oa2: {type: openai, base_url: "http://127.0.0.1:9/v1", model: foo}
  or2: {type: openrouter, headers: {X-A: b}}
  gem2: {type: gemini}
  gem3: {type: gemini, base_url: "http://127.0.0.1:9", model: zz}
  oll: {type: ollama, model: "qwen3:8b"}
  vl: {type: vllm, base_url: "http://127.0.0.1:9/v1", model: big, reasoning: enabled}
  cus:
    type: openai_compatible
    base_url: "http://127.0.0.1:9/v1"
    model: fast
    models: [plain, {id: up/stream, alias: fast, reasoning_efforts: [low, high]}, {id: other}]
  al: {type: anthropic, allowed_models: [claude-opus-4-5, claude-opus-5-high, zed]}
  ca: {type: openai_compatible, base_url: "http://127.0.0.1:9/v1", model: fast, models: [{id: up/stream, alias: fast, reasoning_efforts: [low, high]}, {id: other}], allowed_models: [fast-high, zip]}
  cg2: {type: chatgpt, account: bob, models: [xx]}
  cb: {type: claude-bin}
  off: {type: openai, enabled: false}
  ocg: {type: opencode-go}
"""


class CompletionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="term-llm-completion-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.config = self.home / "config/term-llm"
        self.config.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "config"), "PATH": "/usr/bin:/bin"}

    def run_cli(self, *args, env=None):
        return subprocess.run([str(BINARY), *args], cwd=self.home, env={**self.env, **(env or {})},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)

    def complete(self, *args, request="__complete", env=None):
        proc = self.run_cli(request, *args, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[-1].startswith(":"), proc.stdout)
        self.assertIn("Completion ended with directive: ", proc.stderr)
        return lines[:-1], int(lines[-1][1:])

    def check(self, line, want, directive):
        with self.subTest(line):
            got = self.complete(*line.split(" "))
            self.assertEqual(got, (want.split() if isinstance(want, str) else want, directive))

    def test_command_and_flag_names(self):
        self.assertEqual(self.complete("config", "comp"), (["completion\tGenerate shell completion script"], NO_FILE))
        self.assertEqual(self.complete("config", "comp", request="__completeNoDesc"), (["completion"], NO_FILE))
        self.check("config completion ", "bash zsh fish powershell", NO_FILE)
        self.check("config completion bash --i", ["--install\tInstall completions to standard location"], NO_FILE)

    def test_offline_models(self):
        for provider, models, directive in (
            ("agy-bin", "", NO_FILE), ("copilot", "", NO_FILE), ("ollama", "", NO_FILE), ("vllm", "", NO_FILE),
            ("nope", "", NO_FILE), ("debug", "", NO_FILE), ("opencode-go", "glm-5.2", NO_FILE),
            ("venice", "venice-uncensored", NO_FILE), ("obscurify", "z-ai/glm-5.3", NO_FILE),
            ("openrouter", "openrouter/free", NO_FILE), ("grok", "grok-4.6", OPEN), ("zen", "deepseek-v4-flash", NO_FILE),
            ("grok-bin", "grok-4.6 grok-4.5 grok-composer-2.5-fast", OPEN), ("claude-bin", "opus sonnet fable haiku", OPEN),
            ("vibe-bin", "mistral-large-4-0 mistral-medium-latest zai-glm-5-3 zai-glm-5-3-flash deepseek-v4-1-flash-1017", OPEN),
            ("cursor-bin", "auto-smart grok-4.5 composer-2.5 claude-sonnet-5 gpt-5.6-sol", OPEN),
        ):
            self.check(f"ask --provider {provider}:", [f"{provider}:{m}" for m in models.split()], directive)
        self.check("ask -p gemini-", "gemini-high gemini-low gemini-medium gemini-minimal", NO_FILE)
        self.check("ask -p claude-bin:opus-h", "claude-bin:opus-high", NO_FILE)

    def test_configured_providers(self):
        (self.config / "config.yaml").write_text(CONFIG)
        for typed, want, directive in (
            ("a", "agy-bin al an2 anthropic", OPEN), ("of", "", OPEN), ("off:", "", NO_FILE), ("oa2:", "oa2:foo", NO_FILE),
            ("gem", "gem2 gem2-high gem2-low gem2-medium gem2-minimal gem3 gemini gemini-high gemini-low gemini-medium gemini-minimal", OPEN),
            ("gem3:", "gem3:zz", NO_FILE), ("or2:", "", NO_FILE), ("ocg:", "", NO_FILE), ("oll:", "oll:qwen3:8b", NO_FILE),
            ("vl-", "vl-high vl-low vl-max vl-medium vl-minimal vl-xhigh", NO_FILE), ("vl:", "vl:big", NO_FILE),
            ("cus:", "cus:fast cus:fast-low cus:fast-high cus:plain cus:other", OPEN), ("cus-", "cus-high cus-low", NO_FILE),
            ("cus:up/stream", "", NO_FILE), ("al:", "al:claude-opus-4-5 al:zed", OPEN), ("al-", "", OPEN),
            ("al:claude-opus-4-5", "al:claude-opus-4-5 al:claude-opus-4-5-low al:claude-opus-4-5-medium al:claude-opus-4-5-high", OPEN),
            ("al:claude-opus-5", "al:claude-opus-5-high", NO_FILE), ("ca:", "ca:fast-high ca:zip", NO_FILE),
            ("ca-", "ca-high", NO_FILE), ("cg2:", "cg2:xx", NO_FILE), ("cb:", "cb:opus cb:sonnet cb:fable cb:haiku", OPEN),
        ):
            self.check(f"ask -p {typed}", want, directive)
        self.check("image -p ", "ca chatgpt cus debug flux gemini openai openrouter venice xai", OPEN)
        self.check("image -p venice:", "venice:nano-banana-pro", NO_FILE)
        self.check("image -p cus:", "cus:fast cus:plain cus:other cus:fast-low cus:fast-high", NO_FILE)
        self.check("image -p al:", "", NO_FILE)
        for key, want in (
            ("providers.cus.model ", "fast plain other fast-low fast-high"), ("providers.cus.reasoning ", "auto enabled disabled"),
            ("providers.cus.fast_provider a", "agy-bin al an2 anthropic"), ("providers.al.model ", "claude-opus-4-5 claude-opus-5-high zed"),
            ("providers.al.credentials ", "api_key"), ("providers.anthropic.credentials ", "api_key claude"),
            ("providers.cus.enabled ", "true false"), ("providers.nope.model ", ""), ("default_provider of", "off"),
            ("image.venice.model ", "nano-banana-pro"), ("image.venice.edit_model ", ""),
            ("embed.provider ", "gemini openai chatgpt venice jina voyage ollama"),
            ("classify.default_provider ", "cloudflare openai typesafe"), ("approval.default_mode ", "prompt auto"),
        ):
            self.check(f"config set {key}", want, NO_FILE)
        self.check("config get exec.", "exec.approval_mode exec.instructions exec.model exec.provider exec.suggestions", NO_FILE)
        self.check("config get providers.cus.base", "providers.cus.base_url", NO_FILE)

    def test_provider_discovery_limits_choices(self):
        (self.config / "config.yaml").write_text("provider_discovery: env\nproviders:\n  mine: {type: openai, model: m}\n")
        self.assertEqual(self.complete("ask", "-p", "", env={"XAI_API_KEY": "k"}), (["mine", "xai"], OPEN))
        self.check("ask -p openai:", "", NO_FILE)
        (self.config / "config.yaml").write_text("provider_discovery: config\nproviders:\n  mine: {type: openai, model: m}\n")
        self.assertEqual(self.complete("ask", "-p", "", env={"XAI_API_KEY": "k"}), (["mine"], OPEN))

    def test_unreadable_config_keeps_builtin_names(self):
        (self.config / "config.yaml").write_text("providers: [\n")
        names, directive = self.complete("ask", "-p", "g")
        self.assertEqual((names, directive), (["gemini", "grok", "grok-bin"], OPEN))
        self.assertEqual(self.complete("ask", "--agent", "x"), ([], ERROR))

    def test_flags_before_the_command(self):
        proc = self.run_cli("__complete", "-p", "openai", "e")
        self.assertEqual(proc.stdout, "edit\tEdit files using AI assistance\nexec\tTranslate natural language to CLI commands\n:4\n")
        self.assertEqual(proc.stderr, "Completion ended with directive: 4\n")
        self.check("-p claude-bin:s", "claude-bin:sonnet", OPEN)
        self.check("--approval=a", "auto", NO_FILE)
        self.check("-p openai ask --approval y", "yolo", NO_FILE)
        names, directive = self.complete("-p", "openai", "--s", request="__completeNoDesc")
        self.assertEqual((names, directive), (["--session-db", "--stats", "--search", "--system-message", "--skills"], NO_FILE))

    def test_fixed_choices(self):
        self.check("ask --tools re", "read_file", OPEN)
        self.check("ask --tools a", "all ask_user", OPEN)
        self.check("ask --tools read_file,gr", "read_file,grep", OPEN)
        self.check("ask --tools grep,gr", "", OPEN)
        self.check("ask --mcp-config ", "json", EXT)
        self.check("image --size ", "1K 2K 4K native", NO_FILE)
        self.check("embed --format ", "json array plain", NO_FILE)
        self.check("embed -p v", "venice voyage", OPEN)
        self.check("usage -p c", "chatgpt claude-bin cursor-bin claude-code claude copilot", NO_FILE)
        self.check("transcribe --provider mistral --model ", "voxtral-mini-latest voxtral-small-latest", NO_FILE)
        self.check("transcribe --provider whisper-cli --model ", "", DEFAULT)
        self.check("serve web ", ["api\tHTTP server with API endpoints only (no UI)",
                                  "jobs\tAsync job runner with HTTP management API", "telegram\tTelegram bot"], NO_FILE)

    def test_agents_and_skills(self):
        agent = self.config / "agents/zz-mine"
        agent.mkdir(parents=True)
        (agent / "agent.yaml").write_text("name: zz-mine\n")
        (self.config / "agents/zz-empty").mkdir()
        skill = self.config / "skills/zz-skill"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: zz-skill\ndescription: d\n---\nbody\n")
        self.check("ask --agent zz", "zz-mine", NO_FILE)
        self.check("ask --agent ./", "", DIRS)
        self.check("chat @zz", "@zz-mine", NO_FILE)
        self.check("chat zz", "", DEFAULT)
        self.check("agents show zz", "zz-mine", NO_FILE)
        self.check("agents show zz-mine ", "", NO_FILE)
        self.assertIn("developer", self.complete("ask", "-a", "")[0])
        self.check("skills show zz", "zz-skill", NO_FILE)
        self.check("ask --skills zz", "all none zz-skill", NO_FILE)

    def test_mcp(self):
        self.check("mcp info ", "", NO_FILE)
        self.check("ask --mcp ", "", NO_FILE)
        (self.config / "mcp.json").write_text(json.dumps({"servers": {"web": {"command": "x"}, "files": {"command": "y"}}}))
        self.check("mcp info ", "files web", NO_FILE)
        self.check("mcp remove files ", "", NO_FILE)
        self.check("ask --mcp web,", "web,files", OPEN)
        self.check("mcp run files ", "", NO_FILE)
        tools = [{"Name": "read", "Description": "", "Schema": {"properties": {"path": {}, "limit": {}}}}, {"Name": "write", "Description": "", "Schema": None}]
        (self.config / "mcp-tools-cache.json").write_text(json.dumps({"servers": {"files": tools}}))
        self.check("mcp run files ", "read write", OPEN)
        self.check("mcp run files read ", "limit= path= read write", OPEN)
        self.check("mcp run files read path=", "", OPEN)

    def test_jobs(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                rows = ([{"id": "run_1", "status": "running", "job_id": "job_1"}] if "/runs" in self.path
                        else [{"id": "job_1", "name": "Nightly"}])
                body = json.dumps({"data": rows}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        where = ["--server", f"http://127.0.0.1:{server.server_port}", "--token", "secret"]
        self.assertEqual(self.complete("jobs", "get", *where, ""), (["Nightly\tjob_1", "job_1\tNightly"], NO_FILE))
        self.assertEqual(self.complete("jobs", "pause", *where, "night"), (["Nightly\tjob_1"], NO_FILE))
        self.assertEqual(self.complete("jobs", "run", "get", *where, "run"), (["run_1\trunning job_1"], NO_FILE))
        self.assertEqual(seen[0], ("/v2/jobs?limit=500", "Bearer secret"))
        self.assertEqual(seen[2][0], "/v2/runs?limit=200&offset=0&summary=true")
        env = {"TERM_LLM_JOBS_TOKEN": "from-env"}
        for token, sent in ((), "Bearer from-env"), (("--token=",), None):
            self.complete("jobs", "get", *where[:2], *token, "", env=env)
            self.assertEqual(seen[-1][1], sent)
        self.assertEqual(self.complete("jobs", "get", "--server", "http://127.0.0.1:1", ""), ([], NO_FILE))

    def test_memory(self):
        self.check("memory status --agent ", "", NO_FILE)
        for agent, path in (("jarvis", "b.md"), ("jarvis", "a.md"), ("other", "c.md")):
            proc = self.run_cli("memory", "fragments", "add", path, "--agent", agent, "--content", "text")
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.check("memory status --agent ", "jarvis other", NO_FILE)
        self.check("memory fragments show ", "a.md b.md c.md", NO_FILE)
        self.check("memory fragments sources --agent jarvis ", "a.md b.md", NO_FILE)
        bad = self.home / "bad.db"
        bad.write_text("not a database")
        self.assertEqual(self.complete("memory", "status", "--db", str(bad), "--agent", ""), ([], ERROR))

    def test_scripts(self):
        for shell, marker in (("bash", "complete -F __term_llm_complete term-llm"), ("zsh", "#compdef term-llm"), ("fish", "__term_llm"), ("powershell", "Register-ArgumentCompleter")):
            proc = self.run_cli("config", "completion", shell)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            self.assertIn(marker, proc.stdout)
            self.assertIn("__complete", proc.stdout)
        for args in (["tcsh"], [], ["bash", "zsh"]):
            proc = self.run_cli("config", "completion", *args)
            self.assertEqual((proc.returncode, proc.stdout), (1, ""))

    def install(self, shell, path, setup, env=None):
        script = self.run_cli("config", "completion", shell).stdout
        os.umask(0o077)
        self.addCleanup(os.umask, 0o022)
        proc = self.run_cli("config", "completion", shell, "--install", env=env)
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), proc.stderr)
        self.assertEqual(proc.stderr, f"Installed completions to {path}\n\n{setup}")
        self.assertEqual(path.read_text(), script)
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])

    def test_install(self):
        bash = self.home / ".bash_completion.d/term-llm"
        self.install("bash", bash, f"Add to ~/.bashrc:\n  source {bash}\n")
        self.assertEqual(stat.S_IMODE(bash.stat().st_mode), 0o644)
        data = {"XDG_DATA_HOME": str(self.home / "data")}
        zsh = self.home / "data/zsh/site-functions/_term-llm"
        self.install("zsh", zsh, f"Ensure ~/.zshrc has (before compinit):\n  fpath+=({zsh.parent})\n"
                     "  autoload -U compinit && compinit\n\nThen restart your shell\n", data)
        fish = self.home / "config/fish/completions/term-llm.fish"
        self.install("fish", fish, "Completions will be loaded automatically.\nRestart your shell or run: exec fish\n")
        # A relative XDG directory is ignored.
        power = self.home / ".config/powershell/completions/term-llm.ps1"
        self.install("powershell", power, f"Add to your PowerShell profile:\n  . {power}\n", {"XDG_CONFIG_HOME": "relative"})

    def test_install_keeps_symlinks_and_modes(self):
        real = self.home / "dotfiles/completion"
        real.parent.mkdir()
        real.write_text("old")
        real.chmod(0o600)
        link = self.home / ".bash_completion.d/term-llm"
        link.parent.mkdir()
        link.symlink_to(real)
        self.assertEqual(self.run_cli("config", "completion", "bash", "--install").returncode, 0)
        self.assertTrue(link.is_symlink())
        self.assertIn("__complete", real.read_text())
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o600)

    def test_install_reports_failures(self):
        (self.home / ".bash_completion.d").write_text("a file")
        proc = self.run_cli("config", "completion", "bash", "--install")
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(proc.stderr.startswith(f"Error: failed to create directory {self.home}/.bash_completion.d: "), proc.stderr)
        proc = self.run_cli("config", "completion", "bash", "--install", env={"HOME": ""})
        self.assertEqual((proc.returncode, proc.stderr), (1, "Error: failed to get home directory: $HOME is not defined\n"))


if __name__ == "__main__":
    BINARY = Path(sys.argv.pop(1)).resolve()
    unittest.main()
