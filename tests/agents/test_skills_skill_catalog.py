#!/usr/bin/env python3
"""Offline skill catalog tests.

Run with: python3 -B tests/agents/test_skills_skill_catalog.py ./term-llm

Exercises the real `skills`, `skills --user` and `skills show NAME` commands
against conflicting XDG, HOME and project roots: default project
non-discovery, explicit global opt-in, legacy skill.md fallback with
higher-priority malformed shadows, metadata display and body exclusion from
list output. Only synthetic temporary roots are used; no marketplace or
network command is invoked.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


MAX_DIAGNOSTIC = 4096

DESC_XDG_SHARED = "n04c-desc-xdg-shared"
DESC_HOME_SHADOW = "n04c-desc-home-shadow"
DESC_PROJECT_SHARED = "n04c-desc-project-shared"
DESC_XDG_SHARED_OPTIN = "n04c-desc-xdg-shared-optin"
DESC_XDG_ONLY = "n04c-desc-xdg-only"
DESC_HOME_ONLY = "n04c-desc-home-only"
DESC_LEGACY_OK = "n04c-desc-legacy-ok"
DESC_LINE_BLOCK = "n04c-desc-line-folded\nsecond-row-sentinel"
DESC_LINE_SANITIZED = "n04c-desc-line-folded second-row-sentinel"
DESC_DUAL_UPPER = "n04c-desc-dual-upper"
DESC_DUAL_LOWER = "n04c-desc-dual-lower"
DESC_META = "n04c-desc-meta"
DESC_HOME_CONFIG = "n04c-desc-home-config"
DESC_PROJECT_ONLY = "n04c-desc-project-only"
DESC_CONFIG_ROOT = "n04c-desc-config-root"
DESC_HOME_ROOT = "n04c-desc-home-root"
DESC_HOME_CONFIG_SHARED = "n04c-desc-home-config-shared"
DESC_HOME_DOT_SHARED = "n04c-desc-home-dot-shared"
DESC_SHADOW_LOWER = "n04c-desc-shadow-lower"
DESC_LEGACY_SHADOW_LOWER = "n04c-desc-legacy-shadow-lower"
DESC_DUAL_BAD_LOWER = "n04c-desc-dual-bad-lower"
DESC_UNSUPPORTED = "n04c-desc-unsupported"
DESC_VALID = "n04c-desc-valid"
DESC_CLAUDE = "n04c-desc-claude"
DESC_OUTSIDE = "n04c-desc-outside"

RAW_SHADOW = "RAW-SHADOW-SECRET-n04c-1a2b"
RAW_LEGACY_SHADOW = "RAW-LEGACY-SECRET-n04c-3c4d"

BODY_XDG_SHARED = "BODY-n04c-XDG-SHARED-6a1f"
BODY_HOME_SHARED = "BODY-n04c-HOME-SHARED-2b7e"
BODY_PROJECT_SHARED = "BODY-n04c-PROJECT-SHARED-9c3d"
BODY_XDG_ONLY = "BODY-n04c-XDG-ONLY-4e8a"
BODY_HOME_ONLY = "BODY-n04c-HOME-ONLY-7f2b"
BODY_LEGACY_OK = "BODY-n04c-LEGACY-OK-1d5c"
BODY_LINE = "BODY-n04c-LINE-6e9a"
BODY_DUAL_UPPER = "BODY-n04c-DUAL-UPPER-3a4f"
BODY_DUAL_LOWER = "BODY-n04c-DUAL-LOWER-8b1c"
BODY_META = "BODY-n04c-META-5c2d"
BODY_HOME_CONFIG = "BODY-n04c-HOME-CONFIG-0e7d"
BODY_PROJECT_ONLY = "BODY-n04c-PROJECT-ONLY-aa91"
BODY_CONFIG_ROOT = "BODY-n04c-CONFIG-ROOT-ab12"
BODY_HOME_ROOT = "BODY-n04c-HOME-ROOT-cd23"
BODY_HOME_CONFIG_SHARED = "BODY-n04c-HOME-CONFIG-SHARED-ef34"
BODY_HOME_DOT_SHARED = "BODY-n04c-HOME-DOT-SHARED-0156"
BODY_SHADOW_LOWER = "BODY-n04c-SHADOW-LOWER-bb42"
BODY_LEGACY_SHADOW_LOWER = "BODY-n04c-LEGACY-SHADOW-LOWER-cc53"
BODY_DUAL_BAD_LOWER = "BODY-n04c-DUAL-BAD-LOWER-dd64"
BODY_UNSUPPORTED = "BODY-n04c-UNSUPPORTED-ee75"
BODY_VALID = "BODY-n04c-VALID-ff86"
BODY_CLAUDE = "BODY-n04c-CLAUDE-1234"
BODY_OUTSIDE = "BODY-n04c-OUTSIDE-5678"

# Every instruction body sentinel must stay out of discovery/list output.
ALL_BODIES = (
    BODY_XDG_SHARED,
    BODY_HOME_SHARED,
    BODY_PROJECT_SHARED,
    BODY_XDG_ONLY,
    BODY_HOME_ONLY,
    BODY_LEGACY_OK,
    BODY_LINE,
    BODY_DUAL_UPPER,
    BODY_DUAL_LOWER,
    BODY_META,
    BODY_HOME_CONFIG,
    BODY_PROJECT_ONLY,
    BODY_CONFIG_ROOT,
    BODY_HOME_ROOT,
    BODY_HOME_CONFIG_SHARED,
    BODY_HOME_DOT_SHARED,
    BODY_SHADOW_LOWER,
    BODY_LEGACY_SHADOW_LOWER,
    BODY_DUAL_BAD_LOWER,
    BODY_UNSUPPORTED,
    BODY_VALID,
    BODY_CLAUDE,
    BODY_OUTSIDE,
)

UNSUPPORTED_RE = re.compile(
    r"unsupported|unavailable|invalid|malformed|non[- ]?activatable|not activatable",
    re.IGNORECASE,
)


def decode(data, label):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AssertionError(f"{label}: output is not valid UTF-8: {exc}") from None


def assert_clean_output(data, label):
    text = decode(data, label)
    bad = sorted(
        {
            ord(ch)
            for ch in text
            if (ord(ch) < 0x20 and ch not in "\n\t") or 0x7F <= ord(ch) <= 0x9F
        }
    )
    assert not bad, (label, "raw control characters in output", bad, text[:500])
    for forbidden in ("\x1b", "\r", "\x00", "\u202e"):
        assert forbidden not in text, (label, "unsafe character in output", repr(forbidden), text[:500])


def assert_no_bodies(stdout, stderr, label):
    for sentinel in ALL_BODIES:
        needle = sentinel.encode("utf-8")
        assert needle not in stdout, (label, "instruction body leaked to stdout", sentinel)
        assert needle not in stderr, (label, "instruction body leaked to stderr", sentinel)


def row_count(text, name):
    pattern = re.compile(rf"(?m)^[ \t]*{re.escape(name)}(?:[ \t]|$)")
    return len(pattern.findall(text))


def assert_catalog_success(result, label):
    assert result.returncode == 0, (
        label,
        "exit status",
        result.returncode,
        result.stdout[:500],
        result.stderr[:500],
    )
    assert result.stdout.strip(), (label, "empty catalog output")
    assert len(result.stderr) <= MAX_DIAGNOSTIC, (label, "diagnostic not bounded")
    assert_clean_output(result.stdout, f"{label} stdout")
    assert_clean_output(result.stderr, f"{label} stderr")
    assert_no_bodies(result.stdout, result.stderr, label)
    return decode(result.stdout, f"{label} stdout")


def assert_listed(text, name, label):
    count = row_count(text, name)
    assert count == 1, (label, "expected one catalog row", name, count, text[:800])


def assert_not_listed(text, name, label):
    count = row_count(text, name)
    assert count == 0, (label, "unexpected catalog row", name, count, text[:800])


def assert_show_success(result, label, name, description, source):
    assert result.returncode == 0, (
        label,
        "show exit status",
        result.returncode,
        result.stdout[:500],
        result.stderr[:500],
    )
    assert len(result.stderr) <= MAX_DIAGNOSTIC, (label, "diagnostic not bounded")
    assert_clean_output(result.stdout, f"{label} stdout")
    assert_clean_output(result.stderr, f"{label} stderr")
    text = decode(result.stdout, f"{label} stdout")
    assert re.search(
        rf"(?m)^Skill:[ \t]*{re.escape(name)}[ \t]*$", text
    ), (label, "missing Go-style Skill label", name, text[:500])
    assert re.search(
        rf"(?m)^Description:[ \t]*{re.escape(description)}[ \t]*$", text
    ), (label, "missing Go-style Description label", description, text[:500])
    assert re.search(
        rf"(?m)^Source:[ \t]*{re.escape(source)}[ \t]*$", text
    ), (label, "missing Go-style Source label", source, text[:500])
    return text


def assert_rejected(result, label, root, forbidden=()):
    assert result.returncode == 1, (
        label,
        "expected exit 1",
        result.returncode,
        result.stdout[:400],
        result.stderr[:400],
    )
    assert result.stdout == b"", (label, "rejected command wrote stdout", result.stdout[:400])
    assert result.stderr.strip(), (label, "missing diagnostic")
    assert len(result.stderr) <= MAX_DIAGNOSTIC, (label, "diagnostic not bounded")
    assert_clean_output(result.stderr, f"{label} stderr")
    assert_no_bodies(result.stdout, result.stderr, label)
    text = decode(result.stderr, f"{label} stderr")
    assert str(root) not in text, (label, "private root path leaked in stderr", text[:400])
    for needle in forbidden:
        assert needle not in text, (label, "sensitive value leaked in stderr", needle, text[:400])
    return text


class Fixture:
    def __init__(self, binary, prefix):
        self.binary = binary
        self._tmp = tempfile.TemporaryDirectory(prefix=prefix)
        self.root = Path(self._tmp.name)
        os.chmod(self.root, 0o700)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.project = self.root / "project"
        self.tmp = self.root / "tmp"
        self.home_skills = self.home / ".skills"
        self.xdg_skills = self.xdg / "term-llm" / "skills"
        self.home_config_skills = self.home / ".config" / "term-llm" / "skills"
        self.project_skills = self.project / ".skills"
        for path in (
            self.home,
            self.home_config_skills,
            self.xdg,
            self.xdg_skills,
            self.project,
            self.project_skills,
            self.tmp,
            self.root / "data",
            self.root / "state",
            self.root / "cache",
        ):
            self.private_dir(path)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._tmp.cleanup()

    def private_dir(self, path):
        path = Path(path)
        missing = []
        current = path
        while not current.exists():
            missing.append(current)
            current = current.parent
        for item in reversed(missing):
            item.mkdir(mode=0o700)
        current = path
        while current != self.root and current.is_relative_to(self.root):
            os.chmod(current, 0o700)
            current = current.parent

    def write(self, path, text):
        path = Path(path)
        self.private_dir(path.parent)
        path.write_bytes(text.encode("utf-8"))
        os.chmod(path, 0o600)

    def write_skill(self, root, name, description, body, manifest="SKILL.md", extra=""):
        bundle = Path(root) / name
        self.private_dir(bundle)
        if "\n" in description:
            indent = "\n".join(f"  {line}" for line in description.split("\n"))
            desc_line = f"description: |\n{indent}\n"
        else:
            desc_line = f"description: {json.dumps(description)}\n"
        content = f"---\nname: {name}\n{desc_line}{extra}---\n{body}\n"
        self.write(bundle / manifest, content)

    def write_raw_skill(self, root, name, manifest, content):
        bundle = Path(root) / name
        self.private_dir(bundle)
        self.write(bundle / manifest, content)

    def config_path(self, home_config=False):
        if home_config:
            return self.home / ".config" / "term-llm" / "config.yaml"
        return self.xdg / "term-llm" / "config.yaml"

    def write_config(self, text, home_config=False):
        self.write(self.config_path(home_config), text)

    def env(self, xdg=True):
        env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.tmp),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "LC_ALL": "C.UTF-8",
            "TERM": "dumb",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "NO_PROXY": "",
        }
        if xdg:
            env["XDG_CONFIG_HOME"] = str(self.xdg)
        return env

    def run(self, *args, xdg=True):
        try:
            return subprocess.run(
                [self.binary, *args],
                cwd=self.project,
                env=self.env(xdg=xdg),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            raise AssertionError(f"catalog command timed out: {args!r}") from None


def test_default_roots_and_show(binary):
    with Fixture(binary, "blood-n04c-default-") as fx:
        fx.write_skill(fx.xdg_skills, "shared-skill", DESC_XDG_SHARED, BODY_XDG_SHARED)
        fx.write_skill(fx.xdg_skills, "xdg-only", DESC_XDG_ONLY, BODY_XDG_ONLY)
        fx.write_skill(fx.xdg_skills, "line-skill", DESC_LINE_BLOCK, BODY_LINE)
        fx.write_skill(fx.xdg_skills, "dual-manifest", DESC_DUAL_UPPER, BODY_DUAL_UPPER)
        fx.write_skill(
            fx.xdg_skills,
            "dual-manifest",
            DESC_DUAL_LOWER,
            BODY_DUAL_LOWER,
            manifest="skill.md",
        )
        fx.write_skill(
            fx.xdg_skills,
            "meta-skill",
            DESC_META,
            BODY_META,
            extra=(
                "license: MIT\n"
                "compatibility: synthetic compatibility\n"
                "metadata:\n"
                "  owner: synthetic-owner\n"
                'argument-hint: "[arg]"\n'
                "context: main\n"
            ),
        )
        fx.write_skill(fx.home_skills, "shared-skill", DESC_HOME_SHADOW, BODY_HOME_SHARED)
        fx.write_skill(fx.home_skills, "home-only", DESC_HOME_ONLY, BODY_HOME_ONLY)
        fx.write_skill(
            fx.home_skills,
            "legacy-ok",
            DESC_LEGACY_OK,
            BODY_LEGACY_OK,
            manifest="skill.md",
        )
        fx.write_skill(
            fx.home_config_skills,
            "home-config-only",
            DESC_HOME_CONFIG,
            BODY_HOME_CONFIG,
        )
        fx.write_skill(fx.project_skills, "project-only", DESC_PROJECT_ONLY, BODY_PROJECT_ONLY)
        fx.write_skill(
            fx.project_skills,
            "shared-skill",
            DESC_PROJECT_SHARED,
            BODY_PROJECT_SHARED,
        )

        for label, args in (("list", ("skills",)), ("user list", ("skills", "--user"))):
            text = assert_catalog_success(fx.run(*args), label)
            assert "Available skills (" in text, (label, "missing Go catalog header", text[:400])
            assert "[user]" in text, (label, "missing Go user source label", text[:400])
            assert "[local]" not in text, (label, "project skills discovered without opt-in")
            for name, description in (
                ("shared-skill", DESC_XDG_SHARED),
                ("xdg-only", DESC_XDG_ONLY),
                ("home-only", DESC_HOME_ONLY),
                ("legacy-ok", DESC_LEGACY_OK),
                ("line-skill", DESC_LINE_SANITIZED),
                ("dual-manifest", DESC_DUAL_UPPER),
                ("meta-skill", DESC_META),
            ):
                assert_listed(text, name, label)
                assert description in text, (label, "missing metadata", name, description)
            assert_not_listed(text, "home-config-only", label)
            assert_not_listed(text, "project-only", label)
            assert DESC_HOME_SHADOW not in text, (label, "lower-priority HOME skill won")
            assert DESC_PROJECT_SHARED not in text, (label, "project skill discovered without opt-in")
            assert DESC_DUAL_LOWER not in text, (label, "lowercase manifest replaced SKILL.md")

        # Direct show resolves the first root and exposes only that entry's metadata.
        text = assert_show_success(
            fx.run("skills", "show", "shared-skill"),
            "show shared-skill",
            "shared-skill",
            DESC_XDG_SHARED,
            "user",
        )
        assert DESC_HOME_SHADOW not in text, "show exposed shadowed HOME description"
        assert DESC_PROJECT_SHARED not in text, "show exposed project description"
        assert BODY_HOME_SHARED not in text and BODY_XDG_SHARED not in text

        assert_show_success(
            fx.run("skills", "show", "legacy-ok"),
            "show legacy-ok",
            "legacy-ok",
            DESC_LEGACY_OK,
            "user",
        )
        text = assert_show_success(
            fx.run("skills", "show", "dual-manifest"),
            "show dual-manifest",
            "dual-manifest",
            DESC_DUAL_UPPER,
            "user",
        )
        assert DESC_DUAL_LOWER not in text, "show used lowercase manifest over SKILL.md"
        text = assert_show_success(
            fx.run("skills", "show", "line-skill"),
            "show line-skill",
            "line-skill",
            DESC_LINE_SANITIZED,
            "user",
        )
        assert DESC_LINE_BLOCK not in text, "show leaked unsanitized multiline description"
        assert_show_success(
            fx.run("skills", "show", "meta-skill"),
            "show meta-skill",
            "meta-skill",
            DESC_META,
            "user",
        )

        # Default non-discovery: cwd .skills and the non-canonical HOME config
        # root are absent from both the catalog and exact lookup.
        for name, description, body in (
            ("project-only", DESC_PROJECT_ONLY, BODY_PROJECT_ONLY),
            ("home-config-only", DESC_HOME_CONFIG, BODY_HOME_CONFIG),
        ):
            result = fx.run("skills", "show", name)
            assert_rejected(
                result,
                f"show {name}",
                fx.root,
                forbidden=(description, body),
            )

        # Invalid selectors fail before lookup and never read outside the catalog.
        outside = fx.root / "outside-skill"
        fx.write_skill(outside, "outside-skill", DESC_OUTSIDE, BODY_OUTSIDE)
        result = fx.run("skills", "show", "../outside-skill")
        assert_rejected(
            result,
            "show path traversal",
            fx.root,
            forbidden=(DESC_OUTSIDE, BODY_OUTSIDE),
        )
        result = fx.run("skills", "show", "Shared-Skill")
        assert_rejected(result, "show uppercase selector", fx.root)


def test_malformed_shadow_and_legacy(binary):
    with Fixture(binary, "blood-n04c-shadow-") as fx:
        # Higher-priority XDG bundles are present but invalid. They must keep
        # their identity, be marked non-activatable, and never fall through to
        # matching HOME bundles (including legacy skill.md bundles).
        fx.write_raw_skill(
            fx.xdg_skills,
            "shadow-skill",
            "SKILL.md",
            (
                "---\n"
                "name: shadow-skill\n"
                "name: shadow-skill\n"
                f"description: {RAW_SHADOW}\n"
                "---\n"
                f"{BODY_XDG_SHARED}\n"
            ),
        )
        fx.write_raw_skill(
            fx.xdg_skills,
            "legacy-shadow",
            "SKILL.md",
            (
                "---\n"
                "name: legacy-shadow\n"
                f"description: [{RAW_LEGACY_SHADOW}\n"
                "---\n"
                f"{BODY_XDG_ONLY}\n"
            ),
        )
        fx.write_raw_skill(
            fx.xdg_skills,
            "dual-bad",
            "SKILL.md",
            "---\nname: dual-bad\nlicense: MIT\n---\nmissing description\n",
        )
        fx.write_skill(
            fx.xdg_skills,
            "dual-bad",
            DESC_DUAL_BAD_LOWER,
            BODY_DUAL_BAD_LOWER,
            manifest="skill.md",
        )
        fx.write_skill(
            fx.xdg_skills,
            "unsupported-skill",
            DESC_UNSUPPORTED,
            BODY_UNSUPPORTED,
            extra="context: fork\n",
        )
        fx.write_skill(fx.xdg_skills, "valid-skill", DESC_VALID, BODY_VALID)
        fx.write_skill(
            fx.home_skills,
            "shadow-skill",
            DESC_SHADOW_LOWER,
            BODY_SHADOW_LOWER,
        )
        fx.write_skill(
            fx.home_skills,
            "legacy-shadow",
            DESC_LEGACY_SHADOW_LOWER,
            BODY_LEGACY_SHADOW_LOWER,
            manifest="skill.md",
        )
        fx.write_skill(
            fx.home_skills,
            "legacy-ok",
            DESC_LEGACY_OK,
            BODY_LEGACY_OK,
            manifest="skill.md",
        )

        text = assert_catalog_success(fx.run("skills"), "shadow list")
        for name in (
            "shadow-skill",
            "legacy-shadow",
            "dual-bad",
            "unsupported-skill",
            "valid-skill",
            "legacy-ok",
        ):
            assert_listed(text, name, "shadow list")
        assert DESC_VALID in text and DESC_LEGACY_OK in text
        for description, body in (
            (DESC_SHADOW_LOWER, BODY_SHADOW_LOWER),
            (DESC_LEGACY_SHADOW_LOWER, BODY_LEGACY_SHADOW_LOWER),
            (DESC_DUAL_BAD_LOWER, BODY_DUAL_BAD_LOWER),
            (DESC_UNSUPPORTED, BODY_UNSUPPORTED),
            (RAW_SHADOW, RAW_SHADOW),
            (RAW_LEGACY_SHADOW, RAW_LEGACY_SHADOW),
        ):
            assert description not in text, (
                "shadow list leaked lower/raw content",
                description,
            )
            assert body not in text, ("shadow list leaked body", body)
        assert UNSUPPORTED_RE.search(text), (
            "shadow list did not mark unsupported entries",
            text[:800],
        )

        for name, forbidden in (
            (
                "shadow-skill",
                (
                    DESC_SHADOW_LOWER,
                    BODY_SHADOW_LOWER,
                    RAW_SHADOW,
                    BODY_XDG_SHARED,
                ),
            ),
            (
                "legacy-shadow",
                (
                    DESC_LEGACY_SHADOW_LOWER,
                    BODY_LEGACY_SHADOW_LOWER,
                    RAW_LEGACY_SHADOW,
                    BODY_XDG_ONLY,
                ),
            ),
            (
                "dual-bad",
                (DESC_DUAL_BAD_LOWER, BODY_DUAL_BAD_LOWER),
            ),
            (
                "unsupported-skill",
                (DESC_UNSUPPORTED, BODY_UNSUPPORTED),
            ),
        ):
            result = fx.run("skills", "show", name)
            stderr = assert_rejected(result, f"show shadowed {name}", fx.root, forbidden)
            assert UNSUPPORTED_RE.search(stderr), (
                f"show shadowed {name}: diagnostic did not identify unsupported entry",
                stderr[:400],
            )

        assert_show_success(
            fx.run("skills", "show", "valid-skill"),
            "show valid-skill",
            "valid-skill",
            DESC_VALID,
            "user",
        )
        assert_show_success(
            fx.run("skills", "show", "legacy-ok"),
            "show legacy-ok in shadow fixture",
            "legacy-ok",
            DESC_LEGACY_OK,
            "user",
        )


def test_explicit_project_discovery(binary):
    with Fixture(binary, "blood-n04c-project-") as fx:
        fx.write_config("skills:\n  include_project_skills: true\n")
        fx.write_skill(fx.xdg_skills, "shared-skill", DESC_XDG_SHARED_OPTIN, BODY_XDG_SHARED)
        fx.write_skill(fx.xdg_skills, "xdg-only", DESC_XDG_ONLY, BODY_XDG_ONLY)
        fx.write_skill(fx.home_skills, "home-only", DESC_HOME_ONLY, BODY_HOME_ONLY)
        fx.write_skill(fx.project_skills, "shared-skill", DESC_PROJECT_SHARED, BODY_PROJECT_SHARED)
        fx.write_skill(fx.project_skills, "project-only", DESC_PROJECT_ONLY, BODY_PROJECT_ONLY)

        text = assert_catalog_success(fx.run("skills"), "project list")
        assert "[local]" in text, ("project list", "missing Go local source label", text[:400])
        assert "[user]" in text, ("project list", "missing Go user source label", text[:400])
        for name, description in (
            ("project-only", DESC_PROJECT_ONLY),
            ("shared-skill", DESC_PROJECT_SHARED),
            ("xdg-only", DESC_XDG_ONLY),
            ("home-only", DESC_HOME_ONLY),
        ):
            assert_listed(text, name, "project list")
            assert description in text, ("project list", "missing metadata", name, description)
        assert DESC_XDG_SHARED_OPTIN not in text, "project skill did not precede XDG skill"
        assert BODY_PROJECT_SHARED not in text and BODY_PROJECT_ONLY not in text

        text = assert_catalog_success(fx.run("skills", "--user"), "project user list")
        assert "[local]" not in text, "skills --user included the project root"
        assert_listed(text, "shared-skill", "project user list")
        assert_listed(text, "xdg-only", "project user list")
        assert_listed(text, "home-only", "project user list")
        assert_not_listed(text, "project-only", "project user list")
        assert DESC_XDG_SHARED_OPTIN in text, "skills --user did not resolve user skill"
        assert DESC_PROJECT_SHARED not in text, "skills --user used project shadow"
        assert BODY_PROJECT_SHARED not in text and BODY_PROJECT_ONLY not in text

        text = assert_show_success(
            fx.run("skills", "show", "project-only"),
            "show project-only",
            "project-only",
            DESC_PROJECT_ONLY,
            "local",
        )
        assert DESC_XDG_SHARED_OPTIN not in text
        assert_show_success(
            fx.run("skills", "show", "shared-skill"),
            "show project shared",
            "shared-skill",
            DESC_PROJECT_SHARED,
            "local",
        )

        # Explicit false behaves like the secure default.
        fx.write_config("skills:\n  include_project_skills: false\n")
        text = assert_catalog_success(fx.run("skills"), "project false list")
        assert_not_listed(text, "project-only", "project false list")
        assert_listed(text, "shared-skill", "project false list")
        assert DESC_XDG_SHARED_OPTIN in text, "false opt-in did not restore user skill"
        assert DESC_PROJECT_SHARED not in text, "project skill listed with explicit false"

        # A non-boolean opt-in is rejected rather than treated as truthy.
        fx.write_config('skills:\n  include_project_skills: "yes"\n')
        result = fx.run("skills")
        assert_rejected(
            result,
            "non-boolean project opt-in",
            fx.root,
            forbidden=(DESC_PROJECT_ONLY, BODY_PROJECT_ONLY),
        )


def test_home_config_fallback_and_filters(binary):
    with Fixture(binary, "blood-n04c-home-") as fx:
        fx.write_config("skills:\n  include_project_skills: true\n", home_config=True)
        fx.write_skill(
            fx.home_config_skills,
            "config-root-skill",
            DESC_CONFIG_ROOT,
            BODY_CONFIG_ROOT,
        )
        fx.write_skill(
            fx.home_config_skills,
            "shared-skill",
            DESC_HOME_CONFIG_SHARED,
            BODY_HOME_CONFIG_SHARED,
        )
        fx.write_skill(fx.home_skills, "home-root-skill", DESC_HOME_ROOT, BODY_HOME_ROOT)
        fx.write_skill(
            fx.home_skills,
            "shared-skill",
            DESC_HOME_DOT_SHARED,
            BODY_HOME_DOT_SHARED,
        )
        fx.write_skill(fx.xdg_skills, "xdg-only", DESC_XDG_ONLY, BODY_XDG_ONLY)
        fx.write_skill(fx.project_skills, "project-only", DESC_PROJECT_ONLY, BODY_PROJECT_ONLY)
        fx.write_skill(
            fx.home / ".claude" / "skills",
            "claude-skill",
            DESC_CLAUDE,
            BODY_CLAUDE,
        )

        # With XDG_CONFIG_HOME unset, HOME/.config supplies both the config
        # opt-in and the canonical term-llm/skills root; the unused XDG tree
        # and ecosystem directories are ignored.
        text = assert_catalog_success(fx.run("skills", xdg=False), "home fallback list")
        assert "[local]" in text, ("home fallback list", "missing Go local source label", text[:400])
        assert "[user]" in text, ("home fallback list", "missing Go user source label", text[:400])
        for name, description in (
            ("config-root-skill", DESC_CONFIG_ROOT),
            ("home-root-skill", DESC_HOME_ROOT),
            ("shared-skill", DESC_HOME_CONFIG_SHARED),
            ("project-only", DESC_PROJECT_ONLY),
        ):
            assert_listed(text, name, "home fallback list")
            assert description in text, (
                "home fallback list",
                "missing metadata",
                name,
                description,
            )
        assert_not_listed(text, "xdg-only", "home fallback list")
        assert_not_listed(text, "claude-skill", "home fallback list")
        assert DESC_HOME_DOT_SHARED not in text, "HOME/.skills preceded HOME/.config root"

        text = assert_catalog_success(fx.run("skills", "--user", xdg=False), "home fallback user list")
        assert_not_listed(text, "project-only", "home fallback user list")
        assert_listed(text, "config-root-skill", "home fallback user list")
        assert_listed(text, "home-root-skill", "home fallback user list")
        assert DESC_HOME_CONFIG_SHARED in text
        assert_not_listed(text, "claude-skill", "home fallback user list")

        assert_show_success(
            fx.run("skills", "show", "shared-skill", xdg=False),
            "show home config shared",
            "shared-skill",
            DESC_HOME_CONFIG_SHARED,
            "user",
        )

        text = assert_catalog_success(fx.run("skills"), "ecosystem filter baseline")
        assert_not_listed(text, "claude-skill", "ecosystem filter baseline")

        # Unsupported filters/options and invalid invocations fail offline
        # without scanning ecosystem roots or writing any files.
        forbidden_claude = (DESC_CLAUDE, BODY_CLAUDE)
        for label, args in (
            ("source claude filter", ("skills", "--source", "claude")),
            ("unknown filter", ("skills", "--source", "marketplace")),
            ("unknown option", ("skills", "--browse")),
            ("missing show name", ("skills", "show")),
        ):
            result = fx.run(*args)
            stderr = assert_rejected(result, label, fx.root, forbidden=forbidden_claude)
            assert "claude-skill" not in stderr, (label, "ecosystem identity leaked", stderr[:300])


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_skills_skill_catalog.py ./term-llm")
    binary = str(Path(sys.argv[1]).resolve())
    test_default_roots_and_show(binary)
    test_malformed_shadow_and_legacy(binary)
    test_explicit_project_discovery(binary)
    test_home_config_fallback_and_filters(binary)
    print("OK: skill catalog discovery, precedence, opt-in, shadows and metadata")


if __name__ == "__main__":
    main()
