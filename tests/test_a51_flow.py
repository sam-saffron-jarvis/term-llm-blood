#!/usr/bin/env python3
"""Offline flow mapping checks for typed configuration edits."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile


def check_flow(binary, scratch):
    home = scratch / "home"
    home.mkdir(mode=0o700)
    xdg = scratch / "xdg"
    xdg.mkdir(mode=0o700)
    config = scratch / "config.yaml"
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg),
        "TMPDIR": str(scratch),
        "PATH": "/usr/bin:/bin",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "TERM_LLM_OFFLINE": "1",
    }

    def seed(content):
        config.write_bytes(content)
        config.chmod(0o600)

    def run(*args, expected):
        result = subprocess.run(
            [str(binary), "--config", str(config), "config", *args],
            cwd=scratch,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
        )
        assert result.returncode == 0, (args, result)
        assert result.stderr == b"", (args, result.stderr)
        assert result.stdout == expected.encode(), (args, result.stdout)

    def get(key, value):
        run("get", key, expected=f"{value}\n")

    def put(key, value):
        run("set", key, value, expected=f"{key} = {value}\n")
        get(key, value)

    # Empty root flow map, with comments that must stay outside the mapping.
    seed(b"# empty root\n{} # root comment\n")
    put("sessions.enabled", "false")
    inserted = config.read_bytes()
    assert inserted.startswith(b"# empty root\n{"), inserted
    assert inserted.endswith(b"} # root comment\n"), inserted
    put("sessions.enabled", "true")
    assert config.read_bytes() == inserted.replace(b"false", b"true", 1)

    # An empty inline map nested in another inline map. The neighboring
    # sequence contains a shadow leaf and punctuation that must never be edited.
    suffix = b", other: {model: 'shadow', extra: ['] , }', {high: 0012}]} } # providers\n"
    seed(b"providers: { alpha: {}" + suffix + b"ask: {max_turns: 9}\n")
    put("providers.alpha.model", "0012")
    inserted = config.read_bytes()
    assert inserted.startswith(b"providers: { alpha: {"), inserted
    assert b'"0012"' in inserted, inserted
    assert inserted.endswith(suffix + b"ask: {max_turns: 9}\n"), inserted
    put("providers.alpha.model", "vendor/new:1")
    assert config.read_bytes() == inserted.replace(b'"0012"', b'"vendor/new:1"', 1)
    get("providers.other.model", "shadow")
    get("ask.max_turns", "9")

    # Populated maps: both patch a leaf and insert a sibling, retaining
    # Unicode, comments, quote styles, sequence elements and map ordering.
    before = (
        "# Préface\n"
        "{ask: {model: 'old', max_turns: 6, extension: [{label: '雪'}]},\n"
        " chat: {model: 'shadow'}, flags: [false, 'text: {x}', 0007]} # keep\n"
    ).encode()
    seed(before)
    get("ask.model", "old")
    put("ask.model", "v2/model+beta@local")
    replaced = before.replace(b"'old'", b'"v2/model+beta@local"', 1)
    assert config.read_bytes() == replaced
    put("ask.provider", "local")
    inserted = config.read_bytes()
    # Ignore the new pair and its separator, not the bytes of old fields.
    pair = rb'''(?:provider|"provider"|'provider')[ \t]*:[ \t]*"local"'''
    assert len(re.findall(pair, inserted)) == 1, inserted
    assert any(
        re.sub(pattern, b"", inserted, count=1) == replaced
        for pattern in (pair + rb"[ \t]*,[ \t]*", rb",[ \t]*" + pair)
    ), inserted
    get("ask.model", "v2/model+beta@local")
    get("ask.max_turns", "6")
    get("chat.model", "shadow")


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="term-llm-a51-flow-", dir="/tmp") as temp:
        check_flow(binary, Path(temp))
    print("A51 flow mapping checks passed")
