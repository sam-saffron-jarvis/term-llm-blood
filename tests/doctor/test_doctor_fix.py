#!/usr/bin/env python3
"""Tests for `term-llm doctor --fix` and `--yes` / `-y`."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def make_env(root: Path) -> dict[str, str]:
    (root / "home").mkdir(parents=True, exist_ok=True)
    return {
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "xdg"),
        "XDG_DATA_HOME": str(root / "data"),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "TERM_LLM_OFFLINE": "1",
    }


def run_doc(binary: str, root: Path, *args: str, stdin_text: str = ""):
    return subprocess.run(
        [binary, "doctor", *args],
        cwd=str(root),
        env=make_env(root),
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_doctor_fix_declined_does_not_modify_or_backup(binary: str):
    with tempfile.TemporaryDirectory(prefix="doc-fix-deny-") as td:
        root = Path(td)
        cfg = root / "xdg" / "term-llm" / "config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        original = "default_provider: ollama\nexec:\n  suggestons: 4\n"
        cfg.write_text(original, encoding="utf-8")
        cfg.chmod(0o600)

        for stdin_text in ("n\n", ""):
            p = run_doc(binary, root, "--only", "config", "--fix", stdin_text=stdin_text)
            assert p.returncode == 0, (stdin_text, p.returncode, p.stdout, p.stderr)
            assert 'Fix: unknown config key "exec.suggestons"? [y/N]: ' in p.stdout, p.stdout
            assert "warn  unknown config key \"exec.suggestons\" (fixable)" in p.stdout, p.stdout
            assert cfg.read_text(encoding="utf-8") == original, "declined fix modified config"
            baks = [f.name for f in cfg.parent.iterdir() if "doctor-bak" in f.name]
            assert not baks, ("declined fix created backup", baks)


def test_doctor_fix_selective_and_yes_and_json(binary: str):
    with tempfile.TemporaryDirectory(prefix="doc-fix-yes-") as td:
        root = Path(td)
        cfg = root / "xdg" / "term-llm" / "config.yaml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        two_typos = (
            "default_provider: ollama\n"
            "exec:\n"
            "  suggestons: 4\n"
            "bad_section:\n"
            "  nested: 1\n"
            "  other: 2\n"
            "ask:\n"
            "  model: qwen\n"
        )
        cfg.write_text(two_typos, encoding="utf-8")
        cfg.chmod(0o600)

        # Decline first, approve second ("n\ny\n").
        p_mix = run_doc(binary, root, "--only", "config", "--fix", stdin_text="n\ny\n")
        assert p_mix.returncode == 0, (p_mix.returncode, p_mix.stdout, p_mix.stderr)
        assert 'warn  unknown config key "exec.suggestons" (fixable)' in p_mix.stdout, p_mix.stdout
        assert 'fixed unknown config key "bad_section"' in p_mix.stdout, p_mix.stdout
        after_mix = cfg.read_text(encoding="utf-8")
        assert "  suggestons: 4\n" in after_mix, after_mix
        assert (
            "# unknown key commented out by term-llm doctor\n"
            "# bad_section:\n"
            "#   nested: 1\n"
            "#   other: 2\n"
        ) in after_mix, after_mix
        baks = sorted(f for f in cfg.parent.iterdir() if "doctor-bak" in f.name)
        assert len(baks) == 1 and baks[0].read_text(encoding="utf-8") == two_typos

        # Now apply remaining fix with -y and verify clean subsequent doctor run.
        p_y = run_doc(binary, root, "--only", "config", "--fix", "-y")
        assert p_y.returncode == 0, (p_y.returncode, p_y.stdout, p_y.stderr)
        assert 'fixed unknown config key "exec.suggestons"' in p_y.stdout, p_y.stdout
        assert "Nothing to report. 1 ok" in p_y.stdout, p_y.stdout

        p_clean = run_doc(binary, root, "--only", "config")
        assert p_clean.returncode == 0 and "Nothing to report. no findings" in p_clean.stdout, p_clean.stdout

        # --fix --yes --json emits fixed: true and severity: "ok".
        cfg.write_text("default_provider: ollama\nexec:\n  suggestons: 4\n", encoding="utf-8")
        p_json = run_doc(binary, root, "--only", "config", "--fix", "--yes", "--json")
        assert p_json.returncode == 0, (p_json.returncode, p_json.stdout, p_json.stderr)
        report = json.loads(p_json.stdout)
        assert len(report["findings"]) == 1, report
        f = report["findings"][0]
        assert f["title"] == 'unknown config key "exec.suggestons"'
        assert f["severity"] == "ok"
        assert f["fixable"] is True
        assert f["fixed"] is True
        assert "fix_error" not in f


def test_doctor_fix_comments_refuses_unsafe_edit_and_symlink_safety(binary: str):
    import os
    with tempfile.TemporaryDirectory(prefix="doc-fix-sym-") as td:
        root = Path(td)
        cfg_dir = root / "xdg" / "term-llm"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cfg = cfg_dir / "config.yaml"

        # 1. Comments, inline comments, blank lines, and unindented list under unknown key
        content = (
            "# top header comment\n"
            "default_provider: ollama  # inline comment\n"
            "# keep this note\n"
            "bad_list:\n"
            "- item1\n"
            "- item2\n"
            "exec:\n"
            "  # exec comment\n"
            "  suggestons: 4\n"
            "  suggestions: 3  # keep trailing\n"
        )
        cfg.write_text(content, encoding="utf-8")
        cfg.chmod(0o600)

        p = run_doc(binary, root, "--only", "config", "--fix", "--yes")
        assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
        after = cfg.read_text(encoding="utf-8")
        assert "# top header comment\n" in after, after
        assert "default_provider: ollama  # inline comment\n" in after, after
        assert "# keep this note\n" in after, after
        assert "# exec comment\n" in after, after
        assert "  suggestions: 3  # keep trailing\n" in after, after
        assert "# bad_list:\n# - item1\n# - item2\n" in after, after
        assert "  # suggestons: 4\n" in after, after
        assert (cfg.stat().st_mode & 0o777) == 0o600

        # Subsequent doctor run is completely clean
        p_clean = run_doc(binary, root, "--only", "config")
        assert p_clean.returncode == 0 and "Nothing to report. no findings" in p_clean.stdout, p_clean.stdout

        # 2. Unsafe flow-mapping edit (`exec: {suggestons: 4, suggestions: 3}`) must refuse and leave file unchanged
        unsafe = "default_provider: ollama\nexec: {suggestons: 4, suggestions: 3}\n"
        cfg.write_text(unsafe, encoding="utf-8")
        for f in cfg_dir.iterdir():
            if "doctor-bak" in f.name:
                f.unlink()
        p_unsafe = run_doc(binary, root, "--only", "config", "--fix", "--yes", "--json")
        assert p_unsafe.returncode == 1, (p_unsafe.returncode, p_unsafe.stdout, p_unsafe.stderr)
        report = json.loads(p_unsafe.stdout)
        assert any(f.get("fix_error") for f in report["findings"]), report
        assert cfg.read_text(encoding="utf-8") == unsafe, "unsafe edit modified config.yaml"
        baks = [f.name for f in cfg_dir.iterdir() if "doctor-bak" in f.name]
        assert not baks, ("unsafe refused edit should not write backup", baks)

        # 3. Symlinked config.yaml: Blood doctor refuses symlinks (see test_doctor_filecases.py);
        # `--fix --yes` must neither follow nor replace the symlink, nor touch its target or write a backup.
        cfg.unlink()
        real_dir = root / "dotfiles"
        real_dir.mkdir(parents=True, exist_ok=True)
        real_cfg = real_dir / "config.yaml"
        sym_content = "default_provider: ollama\nexec:\n  suggestons: 4\n"
        real_cfg.write_text(sym_content, encoding="utf-8")
        real_cfg.chmod(0o600)
        os.symlink(real_cfg, cfg)

        p_sym = run_doc(binary, root, "--only", "config", "--fix", "--yes")
        assert p_sym.returncode == 1, (p_sym.returncode, p_sym.stdout, p_sym.stderr)
        assert cfg.is_symlink() and os.readlink(cfg) == str(real_cfg), "symlink was modified"
        assert real_cfg.read_text(encoding="utf-8") == sym_content, "symlink target was modified"
        baks = [f.name for f in cfg_dir.iterdir() if "doctor-bak" in f.name]
        assert not baks, ("symlink refusal wrote backup", baks)


if __name__ == "__main__":
    binary = str(Path(sys.argv[1]).resolve())
    test_doctor_fix_declined_does_not_modify_or_backup(binary)
    test_doctor_fix_selective_and_yes_and_json(binary)
    test_doctor_fix_comments_refuses_unsafe_edit_and_symlink_safety(binary)
    print("OK: doctor --fix and --yes/-y")
