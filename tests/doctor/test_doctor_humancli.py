#!/usr/bin/env python3
"""A52: check the human doctor report using isolated offline configuration."""

from pathlib import Path
import subprocess
import sys
import tempfile


def expect(condition, message, result):
    if not condition:
        raise AssertionError((message, result.returncode, result.stdout, result.stderr))


def test_human_report(exe):
    with tempfile.TemporaryDirectory(prefix="a52-humancli-", dir="/tmp") as tmp:
        root = Path(tmp)
        env = {
            "PATH": "/usr/bin:/bin",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "TERM_LLM_OFFLINE": "1",
        }
        for var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            directory = root / var.lower()
            directory.mkdir(mode=0o700)
            env[var] = str(directory)

        config = Path(env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        config.touch(mode=0o600, exist_ok=False)

        def run(source, *args, hidden=None):
            config.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [str(exe), "doctor", *args], cwd=root, env=env,
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=5,
            )
            if hidden and (hidden in result.stdout or hidden in result.stderr):
                raise AssertionError("doctor disclosed a synthetic scalar value")
            expect(config.read_text(encoding="utf-8") == source, "doctor edited config", result)
            return result

        warning_value = "A52_SYNTHETIC_WARNING_VALUE"
        noisy = run(
            "default_provider: ollama\n# Keep this line for the source location.\n"
            f"sessions:\n  enabld: {warning_value}\n",
            "--only", "config", "--skip-deferred", hidden=warning_value,
        )
        expect(noisy.returncode == 0 and not noisy.stderr, "warning must not fail", noisy)
        lines = noisy.stdout.splitlines()
        expect(lines[:1] == ["! Configuration"], "missing warning status", noisy)
        expect(any(line.strip().startswith('warn  unknown config key "sessions.enabld"')
                   for line in lines), "missing warning title", noisy)
        expect("line 4: term-llm ignores this key entirely" in noisy.stdout,
               "missing source location", noisy)
        expect('did you mean "sessions.enabled"?' in noisy.stdout, "missing suggestion", noisy)
        expect("1 warn" in lines, "missing warning summary", noisy)
        fix_lines = [line for line in lines if "--fix" in line]
        expect(fix_lines and all("Go" in line for line in fix_lines),
               "repair advice must qualify --fix as Go-only", noisy)

        clean = run(
            "default_provider: ollama\nsessions:\n  enabled: false\n",
            "--skip-deferred", "--only=config",
        )
        expect(clean.returncode == 0 and not clean.stderr, "clean config must pass", clean)
        expect(clean.stdout == "✓ Configuration\n\nNothing to report. no findings\n",
               "unexpected clean report", clean)

        bad_value = "A52_SYNTHETIC_MALFORMED_VALUE"
        malformed = run(
            f"default_provider: ollama\nexample: @{bad_value}\n",
            "--only", "config", "--skip-deferred", hidden=bad_value,
        )
        expect(malformed.returncode == 1, "malformed YAML must fail", malformed)
        expect(malformed.stdout.startswith("✗ Configuration\n"), "missing error status", malformed)
        expect("error config file is not valid YAML" in malformed.stdout,
               "missing YAML error title", malformed)
        expect("line 2:" in malformed.stdout and "1 error" in malformed.stdout.splitlines(),
               "missing YAML error location or summary", malformed)
        expect(malformed.stderr == "Error: doctor found problems that need attention\n",
               "unexpected doctor error on stderr", malformed)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_humancli.py /absolute/path/to/term-llm")
    test_human_report(Path(sys.argv[1]))
    print("OK: human doctor warns with source and suggestion, passes clean config, and sanitizes errors")
