#!/usr/bin/env python3
"""Doctor recognizes named embed/classify schemas and keeps values private."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


CLEAN = """\
default_provider: ollama
embed:
  provider: embeddings
  providers:
    embeddings:
      type: openai_compatible
      base_url: http://127.0.0.1:1/value-embed-url
      api_key: value-embed-key
      model: value-embed-model
      headers:
        X-Embed.Trace: value-embed-header
classify:
  default_provider: classifier
  providers:
    classifier:
      type: typesafe
      base_url: http://127.0.0.1:1/value-classify-url
      api_key: value-classify-key
      model: value-classify-model
      timeout_seconds: 2
      images: inline
      headers:
        X-Classify.Trace: value-classify-header
image:
  openai:
    headers:
      X-Image.Trace: value-image-header
"""
WITH_UNKNOWNS = CLEAN.replace(
    "      model: value-embed-model\n",
    "      model: value-embed-model\n"
    "      timeout_seconds: value-unsupported-embed\n",
).replace(
    "      images: inline\n",
    "      images: inline\n"
    "      unknown_options:\n"
    "        ignored_child: value-unsupported-classify\n",
)


def check(exe):
    with tempfile.TemporaryDirectory(prefix="named-") as tmp:
        root = Path(tmp).resolve()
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

        def run(*flags):
            result = subprocess.run(
                [str(exe), "doctor", "--only", "config", "--skip-deferred", *flags],
                cwd=root, env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", timeout=5,
            )
            assert all("value-" not in output for output in (result.stdout, result.stderr)), (
                "doctor exposed a synthetic scalar value"
            )
            assert result.returncode == 0, f"doctor exited {result.returncode}"
            return result.stdout

        def findings():
            try:
                return json.loads(run("--json"))["findings"]
            except (ValueError, KeyError, TypeError):
                raise AssertionError("doctor did not emit a JSON report with findings") from None

        config.write_text(CLEAN, encoding="utf-8")
        assert findings() == [], "valid named providers and headers should produce no findings"

        config.write_text(WITH_UNKNOWNS, encoding="utf-8")
        expected = []
        for path, source_key in (
            ("embed.providers.embeddings.timeout_seconds", "timeout_seconds: value-"),
            ("classify.providers.classifier.unknown_options", "unknown_options:"),
        ):
            line = next(i for i, text in enumerate(WITH_UNKNOWNS.splitlines(), 1)
                        if text.lstrip().startswith(source_key))
            expected.append((f'unknown config key "{path}"', f"line {line}: term-llm ignores this key entirely"))

        actual = findings()
        assert isinstance(actual, list) and len(actual) == len(expected), (
            "expected only outermost unknown keys, not their children or valid headers"
        )
        for finding, (title, detail) in zip(actual, expected):
            assert finding["title"] == title, f"expected {title} in source order"
            assert finding["severity"] == "warn", f"expected a warning for {title}"
            assert finding["detail"].splitlines()[:1] == [detail], f"wrong line for {title}"
            assert finding["fixable"] is True, f"expected Go-style fixable metadata for {title}"

        text = run()
        assert all(title in text and detail in text for title, detail in expected), (
            "human report omitted an unknown key or its source line"
        )
        assert "ignored_child" not in text, "human report included an ignored descendant"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_doctor_named.py /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: named embed/classify fields and headers, outermost warnings, no scalar leaks")
