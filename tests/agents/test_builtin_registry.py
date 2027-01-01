#!/usr/bin/env python3
"""Exercise the native built-in agent catalog without invoking any provider."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest


# Go bundle keys in alphabetical order, with a distinctive description fragment
# for each. The show command can truncate its system prompt preview.
BUILTINS = {
    "active-review": "implement fixes using sub-agents",
    "agent-builder": "Create and edit custom agents",
    "artist": "Image generation and editing expert",
    "changelog": "reports on interesting activity in a git repo",
    "codebase": "questions about source code repositories",
    "commit-message": "Write git commit messages",
    "contain": "Docker Compose workspaces",
    "developer": "Implement code changes, fixes, and features",
    "editor": "File editing assistant",
    "extension-builder": "CSS and JavaScript extensions",
    "extension-reviewer": "Safety review of a term-llm web extension",
    "file-organizer": "renaming them to sensible names",
    "planner": "break down complex tasks before implementation",
    "reviewer": "Code review assistant (read-only)",
    "shell": "Shell command helper",
    "sysadmin": "Debug and administer the local machine",
    "video-editor": "video and audio safely with FFmpeg",
    "web-researcher": "Information gathering with web search",
    "widget-builder": "term-llm Web UI widgets",
}
KEY_ROW = re.compile(
    r"[ \t]*([a-z][a-z0-9-]*)(?:[ \t]+\([^)]*\))?(?:[ \t]+-[ \t]+.*)?[ \t]*"
)
BINARY = None
DEADLINE = None


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-a09-registry-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = self.root / "home"
        xdg = home / ".config"
        config_dir = xdg / "term-llm"
        self.config = config_dir / "config.yaml"
        self.search_path = self.root / "search"
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(xdg),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "TMPDIR": str(self.root),
            "PATH": "/usr/bin:/bin",
        }
        self.write_profile(config_dir / "agents", "fixture-user")
        self.write_profile(self.search_path, "fixture-search")
        self.write_config()

    def write_profile(self, root, key):
        bundle = root / key
        bundle.mkdir(parents=True)
        (bundle / "agent.yaml").write_text(
            f"name: {key}\ndescription: Synthetic {key} profile\n", encoding="utf-8"
        )
        (bundle / "system.md").write_text("Synthetic instructions.\n", encoding="utf-8")

    def write_config(self, *, disable_builtins=False):
        settings = f"agents:\n  search_paths:\n    - {json.dumps(str(self.search_path))}\n"
        if disable_builtins:
            settings += "  use_builtin: false\n"
        self.config.write_text(settings, encoding="utf-8")

    def agents(self, *args, success=True):
        timeout = min(5, DEADLINE - time.monotonic())
        self.assertGreater(timeout, 0, "registry suite exceeded its CLI time budget")
        cmd = [str(BINARY), "agents", *args]
        result = subprocess.run(
            cmd, cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=timeout,
        )
        detail = f"{cmd!r}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        if success:
            self.assertEqual(result.returncode, 0, detail)
        else:
            self.assertNotEqual(result.returncode, 0, detail)
        return result

    def keys(self, *args):
        output = self.agents(*args).stdout
        return [match[1] for line in output.splitlines() if (match := KEY_ROW.fullmatch(line))]

    def test_catalog_filters(self):
        self.assertEqual(self.keys("--builtin"), list(BUILTINS))
        local = ["fixture-user", "fixture-search"]
        self.assertCountEqual(self.keys("--user"), local)
        all_keys = self.keys()
        self.assertCountEqual(all_keys, [*BUILTINS, *local])
        self.assertEqual([key for key in all_keys if key in BUILTINS], list(BUILTINS))

    def test_show_identifies_bundles(self):
        for key, description in BUILTINS.items():
            with self.subTest(key=key):
                output = self.agents("show", key).stdout
                self.assertRegex(output, r"(?mi)^\s*Source:[ \t]*builtin[ \t]*$")
                self.assertIn(description, output)
                if key == "developer":
                    self.assertIn("You are a developer agent", output)
                    self.assertNotIn("{{git_repo}}", output)

    def test_disabled_catalog_has_only_local_profiles(self):
        self.write_config(disable_builtins=True)
        self.assertCountEqual(self.keys(), ["fixture-user", "fixture-search"])
        self.agents("show", "developer", success=False)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    BINARY = Path(sys.argv[1])
    DEADLINE = time.monotonic() + 25
    unittest.main(argv=[sys.argv[0]])
