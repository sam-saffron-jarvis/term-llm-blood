#!/usr/bin/env python3
"""Check explicit local-tool footer labels without submitting a prompt."""

from footer25_fixture import Footer


IDENTITY = "developer · qwen3.5:9b"
THREE = "read_file,glob,grep"


def check_tools(names, wide, medium):
    with Footer(cols=80, args=("--tools", names, "@developer")) as f:
        f.wait(lambda v: v.status == f"{IDENTITY} · {wide}")

        if medium != wide:
            f.resize(40)
            f.wait(lambda v: v.status == f"{IDENTITY} · {medium}")

        f.resize(25)
        f.wait(lambda v: v.status == IDENTITY)
        assert not f.requests, f.requests


if __name__ == "__main__":
    check_tools(THREE, f"tools:{THREE}", "tools:3")
    check_tools(f"{THREE},write_file", "tools:4", "tools:4")
