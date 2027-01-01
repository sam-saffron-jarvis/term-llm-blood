#!/usr/bin/env python3
"""A16 Gemini selector near-misses stay on the absent SDK path without HTTP."""

from pathlib import Path
import sys

from opencode_fixture import OC, gem


def ask(f, selected):
    return f.run("ask", "--text", "--no-spinner", "-p", f"opencode-go:{selected}", "hello")


def main(binary):
    with OC(binary) as f:
        assert not (f.binary.parent / "term-llm-provider-sdk").exists()
        for selected in (
            "Gemini-4-argon-low",
            "gemini-4-argon-LOW",
            "gemini-4-argno-low",
            "gemini-4-argon-contributer-high",
            "gemini-4-argon-low-high",
            "gemini-4-argon-contributor-high-high",
            "gemini-4-argon-max",
            "gemini-4-argon-contributor-ultra",
            "gemini-4-pro-low",
            "gemini-2.5-flash",
        ):
            r = ask(f, selected)
            assert r.returncode != 0, (selected, r.stdout, r.stderr)
            trace = [(q["method"], q["path"]) for q in f.requests]
            assert not trace, (selected, trace)

        f.turns.append(gem("gemini control ok"))
        r = ask(f, "gemini-4-argon-low")
        assert r.returncode == 0 and r.stdout.strip() == "gemini control ok", (r.stdout, r.stderr)
        trace = [(q["method"], q["path"]) for q in f.requests]
        assert trace == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"),
        ], trace


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])
    print("OK: A16 Gemini near-misses send no HTTP; valid selector succeeds")
