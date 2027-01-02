#!/usr/bin/env python3
"""Tests for `term-llm config edit`, `config reset`, and `config edit-mcp`."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


def make_env(root: Path, editor: str = "true", visual: str = "") -> dict[str, str]:
    env = {
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "xdg"),
        "XDG_DATA_HOME": str(root / "data"),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }
    if editor:
        env["EDITOR"] = editor
    if visual:
        env["VISUAL"] = visual
    (root / "home").mkdir(parents=True, exist_ok=True)
    return env


def run_cli(binary: str, root: Path, *args: str, env: dict[str, str], ok: bool = True):
    p = subprocess.run(
        [binary, *args],
        cwd=str(root),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert (p.returncode == 0) == ok, (args, p.returncode, p.stdout, p.stderr)
    return p


def test_config_reset_and_symlinks(binary: str):
    with tempfile.TemporaryDirectory(prefix="cfg-reset-") as td:
        root = Path(td)
        env = make_env(root)
        cfg = root / "xdg" / "term-llm" / "config.yaml"

        p = run_cli(binary, root, "config", "reset", env=env)
        assert p.stdout == f"Config reset to defaults: {cfg}\n", p.stdout
        assert cfg.is_file()
        assert (cfg.stat().st_mode & 0o777) == 0o600
        text = cfg.read_text(encoding="utf-8")
        assert "# term-llm configuration" in text and "default_provider:" in text, text

        # Resulting config must pass `doctor --only config` cleanly.
        p_doc = run_cli(binary, root, "doctor", "--only", "config", env=env)
        assert "Nothing to report." in p_doc.stdout, p_doc.stdout

        # Symlinked config.yaml stays a symlink and resets the real target with 0600.
        real = root / "dotfiles-config.yaml"
        real.write_text("custom: old\n", encoding="utf-8")
        real.chmod(0o644)
        cfg.unlink()
        cfg.symlink_to(real)
        run_cli(binary, root, "config", "reset", env=env)
        assert cfg.is_symlink(), "config reset replaced symlink with regular file"
        assert (real.stat().st_mode & 0o777) == 0o600
        assert "default_provider:" in real.read_text(encoding="utf-8")


def test_config_edit_hardening_and_retarget_protection(binary: str):
    with tempfile.TemporaryDirectory(prefix="cfg-edit-") as td:
        root = Path(td)
        cfg = root / "xdg" / "term-llm" / "config.yaml"

        # 1. Missing config creates private default file and passes logical path to EDITOR/VISUAL.
        marker = root / "seen-path.txt"
        ed_script = root / "ed.sh"
        ed_script.write_text(
            f'#!/bin/sh\necho "$1" > "{marker}"\nprintf "\\n# edited\\n" >> "$1"\nchmod 0644 "$1"\n',
            encoding="utf-8",
        )
        ed_script.chmod(0o755)
        env = make_env(root, editor="", visual=str(ed_script))
        run_cli(binary, root, "config", "edit", env=env)
        assert marker.read_text(encoding="utf-8").strip() == str(cfg)
        assert "# edited" in cfg.read_text(encoding="utf-8")
        assert (cfg.stat().st_mode & 0o777) == 0o600, "config edit must re-harden to 0600 after editor exits"

        # 2. Editor deleting the config is respected (file is not recreated).
        del_script = root / "del.sh"
        del_script.write_text('#!/bin/sh\nrm -f "$1"\n', encoding="utf-8")
        del_script.chmod(0o755)
        run_cli(binary, root, "config", "edit", env=make_env(root, editor=str(del_script)))
        assert not cfg.exists(), "config edit must not recreate a deleted config"

        # 3. Retargeting the config path to a different file during edit is refused.
        victim = root / "victim.txt"
        victim.write_text("do-not-touch\n", encoding="utf-8")
        victim.chmod(0o644)
        retarget = root / "retarget.sh"
        retarget.write_text(f'#!/bin/sh\nrm -f "$1"\nln -s "{victim}" "$1"\n', encoding="utf-8")
        retarget.chmod(0o755)
        p_ref = run_cli(binary, root, "config", "edit", env=make_env(root, editor=str(retarget)), ok=False)
        assert "refusing to harden a different target" in p_ref.stderr, p_ref.stderr
        assert (victim.stat().st_mode & 0o777) == 0o644, "victim permissions must not be touched"
        cfg.unlink()

        # 4. Non-zero editor exit status is preserved.
        fail_ed = root / "fail.sh"
        fail_ed.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
        fail_ed.chmod(0o755)
        p_fail = run_cli(binary, root, "config", "edit", env=make_env(root, editor=str(fail_ed)), ok=False)
        assert p_fail.returncode == 7, p_fail.returncode


def test_config_edit_mcp(binary: str):
    with tempfile.TemporaryDirectory(prefix="cfg-mcp-") as td:
        root = Path(td)
        mcp = root / "xdg" / "term-llm" / "mcp.json"
        seen = root / "mcp-path.txt"
        ed = root / "ed-mcp.sh"
        ed.write_text(f'#!/bin/sh\necho "$1" > "{seen}"\n', encoding="utf-8")
        ed.chmod(0o755)
        env = make_env(root, editor=str(ed))

        run_cli(binary, root, "config", "edit-mcp", env=env)
        assert seen.read_text(encoding="utf-8").strip() == str(mcp)
        assert mcp.is_file()
        assert (mcp.stat().st_mode & 0o777) == 0o600
        assert mcp.read_text(encoding="utf-8") == '{\n  "servers": {}\n}'

        # Existing mcp.json is preserved and not overwritten before opening editor.
        custom = '{\n  "servers": {\n    "demo": {"command": "echo"}\n  }\n}\n'
        mcp.write_text(custom, encoding="utf-8")
        run_cli(binary, root, "config", "edit-mcp", env=env)
        assert mcp.read_text(encoding="utf-8") == custom


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_config_reset_and_symlinks(binary)
    test_config_edit_hardening_and_retarget_protection(binary)
    test_config_edit_mcp(binary)
    print("OK: config edit, config reset, and config edit-mcp")
