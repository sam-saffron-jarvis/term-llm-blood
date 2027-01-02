#!/usr/bin/env python3
"""Configured API keys and proxy tokens never leak into Guardian reviews, output, or logs."""

import json

from classify_fixture import ALLOW as CLS_ALLOW, TOKEN as PROXY_TOKEN, UNSAFE, Proxy
from guardian_fixture import ALLOW, WRITE, Guard

LLM_SECRETS = [
    "FAKE_TOP_SECRET_KEY_111",
    "FAKE_GUARDIAN_SECRET_222",
    "FAKE_APPROVAL_SECRET_333",
    "FAKE_OTHER_PROVIDER_KEY_444",
    "FAKE_OTHER_HEADER_TOKEN_555",
    "FAKE_OLLAMA_API_KEY_666",
]

CLS_SECRETS = [
    PROXY_TOKEN,
    "FAKE_CLS_VENDOR_KEY_888",
    "FAKE_CLS_FALLBACK_KEY_999",
    "FAKE_CLS_TOP_SECRET_AAA",
]


def test_llm_guardian_secrets():
    with Guard(calls=[WRITE], verdicts=[ALLOW]) as g:
        g.file.write_text(
            f"api_key: {LLM_SECRETS[0]}\n"
            "default_provider: ollama\n"
            "approval:\n"
            "  default_mode: auto\n"
            f"  api_key: {LLM_SECRETS[2]}\n"
            "guardian:\n"
            f"  api_key: {LLM_SECRETS[1]}\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: primary\n"
            "    fast_model: judge\n"
            f"    base_url: http://127.0.0.1:{g.port}/v1\n"
            f"    api_key: {LLM_SECRETS[5]}\n"
            "  unused:\n"
            "    type: openai_compatible\n"
            "    model: unused-m\n"
            f"    base_url: http://127.0.0.1:{g.port}/unused\n"
            f"    api_key: {LLM_SECRETS[3]}\n"
            "    headers:\n"
            f"      Authorization: Bearer {LLM_SECRETS[4]}\n",
            encoding="utf-8",
        )
        result = g.run()
        assert result.returncode == 0 and "FINISHED" in result.stdout, (result.stdout, result.stderr)
        assert len(g.reviews) == 1, g.reviews
        review_blob = json.dumps(g.reviews)
        for secret in LLM_SECRETS:
            assert secret not in review_blob, (secret, review_blob)
            assert secret not in result.stdout, (secret, result.stdout)
            assert secret not in result.stderr, (secret, result.stderr)


def test_proxy_token_error_path_secrets():
    token = "FAKE_PROXY_TOKEN_777"
    with Guard(calls=[WRITE], verdicts=[ALLOW]) as g:
        g.file.write_text(
            "default_provider: ollama\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: primary\n"
            "    fast_model: judge\n"
            f"    base_url: http://127.0.0.1:{g.port}/v1\n"
            "    api_key: fixture\n"
            "proxy:\n"
            f"  token: {token}\n",
            encoding="utf-8",
        )
        result = g.run()
        assert result.returncode != 0, (result.stdout, result.stderr)
        assert "auto approval unavailable" in result.stderr, result.stderr
        assert token not in result.stdout and token not in result.stderr, (result.stdout, result.stderr)
        assert not g.reviews and not (g.root / "out.txt").exists()


def test_poisoned_mode_config_secrets():
    poison = "FAKE_POISON_MODE_KEY_BBB"
    with Guard(calls=[WRITE], verdicts=[ALLOW]) as g:
        g.file.write_text(
            "default_provider: ollama\n"
            "approval:\n"
            "  default_mode:\n"
            f"    api_key: {poison}\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: primary\n"
            "    fast_model: judge\n"
            f"    base_url: http://127.0.0.1:{g.port}/v1\n"
            "    api_key: fixture\n",
            encoding="utf-8",
        )
        result = g.run()
        assert result.returncode != 0, (result.stdout, result.stderr)
        assert "invalid approval.default_mode" in result.stderr, result.stderr
        assert poison not in result.stdout and poison not in result.stderr, (result.stdout, result.stderr)
        assert not g.reviews and not (g.root / "out.txt").exists()


def test_classify_guardian_secrets():
    extra = (
        f"api_key: {CLS_SECRETS[3]}\n"
        "providers:\n"
        "  chatgpt:\n"
        "    model: gpt-5\n"
        f"    api_key: {CLS_SECRETS[2]}\n"
        "classify:\n"
        "  providers:\n"
        "    typesafe:\n"
        f"      api_key: {CLS_SECRETS[1]}\n"
    )
    with Proxy([UNSAFE], [CLS_ALLOW], extra=extra) as p:
        result = p.ask()
        assert result.returncode == 0 and "FINISHED" in result.stdout, (result.stdout, result.stderr)
        assert p.ran() == 1 and len(p.classified) == 1 and len(p.reviewed) == 1
        log = p.log()
        assert len(log) == 1, log
        classify_bodies = json.dumps([body for _, body in p.classified])
        review_bodies = json.dumps(p.reviewed)
        log_blob = json.dumps(log)
        for secret in CLS_SECRETS:
            assert secret not in classify_bodies, (secret, classify_bodies)
            assert secret not in review_bodies, (secret, review_bodies)
            assert secret not in log_blob, (secret, log_blob)
            assert secret not in result.stdout, (secret, result.stdout)
            assert secret not in result.stderr, (secret, result.stderr)


if __name__ == "__main__":
    test_llm_guardian_secrets()
    test_proxy_token_error_path_secrets()
    test_poisoned_mode_config_secrets()
    test_classify_guardian_secrets()
    print("OK: guardian secret non-leakage (LLM, proxy error path, poisoned config, classify + fallback + log)")
