#!/usr/bin/env python3
"""A52: doctor diagnoses a typo without changing files or resolving values."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def snapshot(root):
    """Track names (including hidden files), identity, and write timestamps."""
    entries = {}
    for path in [root, *root.rglob("*")]:
        st = path.lstat()
        # Reading config.yaml can update atime on Linux; it is not a write.
        entries[path.relative_to(root)] = (
            st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size,
            st.st_mtime_ns, st.st_ctime_ns,
        )
    return entries


def readonly(exe):
    with tempfile.TemporaryDirectory(prefix="a52-readonly-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        config_home = root / "xdg"
        home.mkdir(mode=0o700)
        config_dir = config_home / "term-llm"
        config_dir.mkdir(mode=0o700, parents=True)
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config_home),
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }

        # Use no usable network authorities, secret references, or shell
        # commands. The only local reference names our synthetic plain file.
        local = root / "a52-file-marker.txt"
        local.write_text("a52-file-content-marker\n", encoding="utf-8")
        old_time = 1_600_000_000_000_000_000
        os.utime(local, ns=(old_time, old_time))
        local_atime = local.stat().st_atime_ns
        markers = (
            "op://%ZZ/a52-op-marker",
            "srv:///a52-srv-marker",
            local.as_uri(),
            "$(a52-unterminated-marker",
        )
        source = f"""\
# Keep this comment and every scalar byte intact.
default_provider: ollama
providers:
  ollama:
    base_url: '{markers[1]}'
    headers:
      X-A52-Op: '{markers[0]}'
      X-A52-File: '{markers[2]}'
      X-A52-Shell: '{markers[3]}'
exec:
  suggestons: 4 # A typo that Go can repair, but Blood must not.
""".encode("utf-8")
        config = config_dir / "config.yaml"
        config.write_bytes(source)
        config.chmod(0o600)
        os.utime(config, ns=(old_time, old_time))
        before = snapshot(root)

        title = 'unknown config key "exec.suggestons"'
        for args in (("--only", "config", "--skip-deferred", "--json"),
                     ("--only=config",)):
            result = subprocess.run(
                [str(exe), "doctor", *args], cwd=root, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                timeout=5,
            )
            assert snapshot(root) == before, (args, "changed metadata or created files/backups")
            assert config.read_bytes() == source, (args, "changed config bytes")
            # Unlike the config itself, the referenced file need not be read
            # at all. An old atime makes an accidental read visible on relatime.
            assert local.stat().st_atime_ns == local_atime, (args, "read deferred file")
            assert result.returncode == 0, (args, result.returncode, result.stdout, result.stderr)
            assert not result.stderr, (args, result.stderr)
            for marker in (*markers, local.name, "a52-file-content-marker", "a52-unterminated-marker"):
                assert marker not in result.stdout, (args, "exposed a deferred value", marker)
            if "--json" in args:
                report = json.loads(result.stdout)
                findings = report["findings"]
                assert len(findings) == 1, report
                assert findings[0]["title"] == title, report
                assert findings[0]["severity"] == "warn", report
                assert findings[0]["fixable"] is True, report
            else:
                assert title in result.stdout, result.stdout


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_readonly.py /absolute/path/to/term-llm")
    readonly(Path(sys.argv[1]))
    print("OK: doctor preserves config bytes and write timestamps, creates no backups, and skips deferred values")
