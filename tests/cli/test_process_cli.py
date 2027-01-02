#!/usr/bin/env python3
"""Tests for `term-llm process list`, `restart`, and `restart-all`."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def make_env(root: Path):
    env = {"LANG": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}
    for name in (
        "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
    ):
        d = root / name.lower()
        d.mkdir(parents=True, mode=0o700, exist_ok=True)
        env[name] = str(d)
    return env


def run_cli(binary: Path, root: Path, env: dict, *args):
    return subprocess.run(
        [str(binary), *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )


def proc_os_start(pid: int) -> str:
    stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    end = stat_text.rfind(")")
    fields = stat_text[end + 1:].split()
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    return f"{boot_id}:{fields[19]}"


def write_record(reg_dir: Path, rec: dict, mode: int = 0o600):
    p = reg_dir / f"{rec['pid']}.json"
    p.write_text(json.dumps(rec), encoding="utf-8")
    p.chmod(mode)
    return p


def check(binary: Path, root: Path):
    env = make_env(root)
    reg_dir = Path(env["XDG_RUNTIME_DIR"]) / "term-llm-processes"

    # 1. Help & empty registry.
    hp = run_cli(binary, root, env, "process", "--help")
    assert hp.returncode == 0, hp
    for tok in ("list", "restart", "restart-all"):
        assert tok in hp.stdout, (tok, hp.stdout)

    p_json = run_cli(binary, root, env, "process", "list", "--json")
    assert p_json.returncode == 0, p_json
    assert json.loads(p_json.stdout) == []

    p_tbl = run_cli(binary, root, env, "process", "list")
    assert p_tbl.returncode == 0, p_tbl
    assert p_tbl.stdout.splitlines()[0].split() == ["PID", "MODE", "INSTANCE", "BUILD", "STATE"]

    # 2. restart-all with 0 targets.
    p_ra = run_cli(binary, root, env, "process", "restart-all")
    assert p_ra.returncode == 0, p_ra
    assert "No registered processes to restart." in p_ra.stdout

    # 3. Live record + stale record cleanup + insecure mode record ignored.
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        live_rec = {
            "pid": helper.pid,
            "os_start": proc_os_start(helper.pid),
            "instance": "inst-live-1",
            "build": "test-build",
            "build_id": "deadbeef",
            "executable": sys.executable,
            "mode": "serve",
            "phase": "ready",
        }
        stale_rec = {
            "pid": 999999,
            "os_start": "stale-boot:1",
            "instance": "inst-stale",
            "build": "old",
            "build_id": "0000",
            "executable": "/bin/true",
            "mode": "chat",
            "phase": "ready",
        }
        bad_mode_rec = {
            "pid": os.getpid(),
            "os_start": proc_os_start(os.getpid()),
            "instance": "inst-bad-mode",
            "build": "bad",
            "build_id": "1111",
            "executable": sys.executable,
            "mode": "chat",
            "phase": "ready",
        }
        live_path = write_record(reg_dir, live_rec, 0o600)
        stale_path = write_record(reg_dir, stale_rec, 0o600)
        bad_mode_path = write_record(reg_dir, bad_mode_rec, 0o644)

        p = run_cli(binary, root, env, "process", "list", "--json")
        assert p.returncode == 0, p
        rows = json.loads(p.stdout)
        assert len(rows) == 1, rows
        assert rows[0]["pid"] == helper.pid
        assert rows[0]["instance"] == "inst-live-1"
        assert rows[0]["mode"] == "serve"
        assert live_path.exists()
        assert not stale_path.exists(), "stale record should be cleaned up"
        assert bad_mode_path.exists(), "non-0600 record must be ignored, not trusted"

        p_t = run_cli(binary, root, env, "process", "list")
        assert p_t.returncode == 0, p_t
        assert str(helper.pid) in p_t.stdout and "inst-live-1" in p_t.stdout

        # 4. Restart validation and fail-closed behavior (must NOT kill helper).
        for bad_args, substr in (
            (("restart", "0"), "positive integer"),
            (("restart", "not-a-pid"), "positive integer"),
            (("restart", "999999"), "no validated process record"),
            (("restart", str(helper.pid), "--timeout", "-1s"), "must not be negative"),
        ):
            bp = run_cli(binary, root, env, "process", *bad_args)
            assert bp.returncode != 0, (bad_args, bp)
            assert substr in bp.stderr, (bad_args, substr, bp.stderr)

        # Validated target fails closed without pidfd and leaves helper alive.
        rp = run_cli(binary, root, env, "process", "restart", str(helper.pid))
        assert rp.returncode != 0, rp
        assert "pidfd" in rp.stderr.lower()
        assert helper.poll() is None, "helper must not have been signalled/killed"
    finally:
        helper.terminate()
        helper.wait(timeout=5)

    # 5. Security refusals: world-readable registry and symlinked registry.
    reg_dir.chmod(0o755)
    p_perm = run_cli(binary, root, env, "process", "list")
    assert p_perm.returncode != 0, p_perm
    assert "0700" in p_perm.stderr

    # Symlinked registry dir must be rejected.
    sym_env = make_env(root / "symcase")
    real_target = root / "symcase" / "real_target"
    real_target.mkdir(mode=0o700)
    sym_reg = Path(sym_env["XDG_RUNTIME_DIR"]) / "term-llm-processes"
    sym_reg.symlink_to(real_target)
    p_sym = run_cli(binary, root, sym_env, "process", "list")
    assert p_sym.returncode != 0, p_sym
    assert "symlink" in p_sym.stderr.lower()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    with TemporaryDirectory(prefix="process-cli-") as tmp:
        check(Path(sys.argv[1]), Path(tmp))
    print("OK: process list, stale cleanup, security refusals, and restart fail-closed")
