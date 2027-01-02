#!/usr/bin/env python3
"""No `agents` command may cost the user the comments in config.yaml.

Go edits the file in place. Until Blood can, its editing commands must be
refused and leave the file byte for byte as it was."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile

CONFIG = """# my header comment
default_provider: ollama # trailing
providers:
  ollama:
    type: openai_compatible
    model: "quoted model"
    base_url: http://127.0.0.1:9/v1
# before agents
agents:
  preferences:
    developer:
      model: old # keep me
"""
COMMENTS = ("# my header comment", "# trailing", "# before agents", "# keep me")


def main():
    binary = os.path.abspath(sys.argv[1])
    with tempfile.TemporaryDirectory() as home:
        config = Path(home, "config", "term-llm", "config.yaml")
        config.parent.mkdir(parents=True)
        env = {"HOME": home, "PATH": os.environ["PATH"], "EDITOR": "false",
               "XDG_CONFIG_HOME": f"{home}/config", "XDG_DATA_HOME": f"{home}/data"}
        for args in (["set", "developer", "max_turns=5"], ["clear", "developer", "model"]):
            config.write_text(CONFIG)
            result = subprocess.run([binary, "agents", *args], env=env, cwd=home, text=True,
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            after = config.read_text()
            if result.returncode:
                assert after == CONFIG, (args, after)
                continue
            lost = [c for c in COMMENTS if c not in after and not (args[0] == "clear" and c == "# keep me")]
            assert not lost, (args, "lost comments", lost)

        # Cause 1: unindented list at the same indent as its key must be accepted by get, set, clear.
        unindented = (
            "k:\n- a\n- b: 1\n  c: 2\n"
            "agents:\n  preferences:\n    developer:\n      model: old\n"
        )
        config.write_text(unindented, encoding="utf-8")
        r_get = subprocess.run([binary, "agents", "get", "developer"], env=env, cwd=home, text=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_get.returncode == 0 and "model: old" in r_get.stdout, (r_get.returncode, r_get.stdout, r_get.stderr)
        r_set = subprocess.run([binary, "agents", "set", "developer", "model=new"], env=env, cwd=home, text=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_set.returncode == 0, (r_set.returncode, r_set.stdout, r_set.stderr)
        after_u = config.read_text(encoding="utf-8")
        assert "k:\n- a\n- b: 1\n  c: 2\n" in after_u and "model: new" in after_u, after_u
        r_clr = subprocess.run([binary, "agents", "clear", "developer", "model"], env=env, cwd=home, text=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_clr.returncode == 0, (r_clr.returncode, r_clr.stdout, r_clr.stderr)
        after_uc = config.read_text(encoding="utf-8")
        assert "k:\n- a\n- b: 1\n  c: 2\n" in after_uc and "agents: {}" in after_uc, after_uc

        # Cause 2: non-ASCII UTF-8 values must not crash or corrupt quoting.
        config.write_text("agents: {}\n", encoding="utf-8")
        for val in ("é: ü", "日本\\n", "'é' #x"):
            r_u = subprocess.run([binary, "agents", "set", "developer", f"model={val}"], env=env, cwd=home, text=True,
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            assert r_u.returncode == 0, (val, r_u.returncode, r_u.stdout, r_u.stderr)
            r_ug = subprocess.run([binary, "agents", "get", "developer"], env=env, cwd=home, text=True,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            assert r_ug.returncode == 0 and f"  model: {val}\n" in r_ug.stdout, (val, r_ug.stdout, r_ug.stderr)

        # Cause 3: multiline quoted string and multiline flow list must be accepted by get, set, clear.
        multiline_cfg = (
            'q: "multi\n  line: # not comment\n  end"\n'
            'agents:\n  preferences:\n    "developer":\n      "model": \'o\'\'x\'\n      mcp: [a,\n        b]\n'
        )
        config.write_text(multiline_cfg, encoding="utf-8")
        r_mg = subprocess.run([binary, "agents", "get", "developer"], env=env, cwd=home, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_mg.returncode == 0 and "  model: o'x\n" in r_mg.stdout and "  mcp: a, b\n" in r_mg.stdout, (r_mg.stdout, r_mg.stderr)
        r_ms = subprocess.run([binary, "agents", "set", "developer", "mcp=x,y", "max_turns=7"], env=env, cwd=home, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_ms.returncode == 0, (r_ms.returncode, r_ms.stdout, r_ms.stderr)
        after_m = config.read_text(encoding="utf-8")
        assert 'q: "multi\n  line: # not comment\n  end"\n' in after_m, after_m
        r_mc = subprocess.run([binary, "agents", "clear", "developer"], env=env, cwd=home, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_mc.returncode == 0, (r_mc.returncode, r_mc.stdout, r_mc.stderr)
        assert 'q: "multi\n  line: # not comment\n  end"\n' in config.read_text(encoding="utf-8")

        # Cause 4: config.yaml as a symlink must remain a symlink and update the real target.
        real_cfg = Path(home, "real-config.yaml")
        real_cfg.write_text("default_provider: ollama\n", encoding="utf-8")
        config.unlink()
        config.symlink_to(real_cfg)
        r_sym = subprocess.run([binary, "agents", "set", "developer", "model=linked"], env=env, cwd=home, text=True,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        assert r_sym.returncode == 0, (r_sym.returncode, r_sym.stdout, r_sym.stderr)
        assert config.is_symlink(), "config.yaml symlink was replaced with a plain file"
        assert config.resolve() == real_cfg.resolve(), (config.resolve(), real_cfg.resolve())
        assert "model: linked" in real_cfg.read_text(encoding="utf-8")
        config.unlink()

        # Cause 5: broken configs (unknown anchor, bare document-end '...') must be refused byte-for-byte unchanged.
        broken_cases = [
            (b"agents:\n  preferences:\n    developer:\n      <<: *nope\n", ["set", "developer", "model=new"]),
            (b"agents:\n  preferences:\n    developer:\n      <<: *nope\n", ["clear", "developer"]),
            (b"...\n", ["set", "tester", "model=a: b", "search=true"]),
            (b"...\n", ["clear", "developer"]),
        ]
        for raw_bytes, args in broken_cases:
            config.write_bytes(raw_bytes)
            r_bad = subprocess.run([binary, "agents", *args], env=env, cwd=home, text=True,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            assert r_bad.returncode != 0, (raw_bytes, args, r_bad.stdout, r_bad.stderr)
            assert config.read_bytes() == raw_bytes, (raw_bytes, args, config.read_bytes())


if __name__ == "__main__":
    main()
