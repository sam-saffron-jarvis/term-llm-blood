#!/usr/bin/env python3
"""Manual /code bridge toggle journey through the real PTY fixture.

Run: python3 -B tests/codemode/test_read_bridge_manual.py ./term-llm

Explicit literal --tools read_file authorizes local read_file bridge calls only
while Code Mode is on. /code off makes local cells pure and clears committed
state; /code on again restores the launch-time ceiling without restoring state.
Local reads and cell output stay local across model prompt traffic. Broad
--tools all or a quoted '*' selection must never mint bridge permission even
after /code on.
"""

import json

from chat_driver import Chat


CANARY = "N07_MANUAL_CANARY_26"
FILE_NAME = "manual-canary.txt"
PROMPT = "manual prompt traffic"
REPLY = "Manual model reply."
BROAD_REPLY = "Broad model reply."


def missing_read_probe():
    """Probe absence and denial with a marker split from its echoed source."""
    return (
        'const t=typeof tools.read_file;let status="NO";'
        'try{await tools.read_file({path:"' + FILE_NAME + '"});status="READ"}'
        'catch(e){status="DENIED"}'
    )


def local_code(session, code, marker, timeout=8):
    session.send("/code " + code + "\r")
    session.expect(marker, timeout=timeout)


def tool_names(request):
    names = []
    for entry in request.get("tools") or []:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function")
        name = function.get("name") if isinstance(function, dict) else entry.get("name")
        if name:
            names.append(name)
    return names


def check_manual_toggle():
    with Chat(args=("--tools", "read_file"), turns=[[REPLY]], cols=120, rows=36) as s:
        (s.root / FILE_NAME).write_text(CANARY + "\n", encoding="utf-8")

        # Before /code on, local cells are pure even with read_file selected.
        local_code(
            s,
            missing_read_probe() + 'text("PRE_"+t+"_"+status)',
            "PRE_undefined_DENIED",
        )
        assert CANARY not in s.text, s.text[-900:]
        assert len(s.requests) == 0, s.requests
        s.read(.1)

        s.send("/code on\r")
        s.read(.15)
        assert len(s.requests) == 0, s.requests

        # While enabled, the literal launch ceiling admits the local bridge.
        on_code = (
            'const r=await tools.read_file({path:"' + FILE_NAME + '"});'
            'store("local_key",r.text.trim());'
            'text("ON_"+Object.keys(tools).join(",")+"_"+'
            '(r.isError===false?"OK":"BAD")+"_"+r.text)'
        )
        local_code(s, on_code, "ON_read_file_OK")
        s.expect(CANARY)
        assert len(s.requests) == 0, s.requests
        s.read(.1)

        # A model round-trip must not carry the local read or cell metadata.
        s.send(PROMPT + "\r")
        s.expect(REPLY, timeout=8)
        s.expect_idle()
        assert len(s.requests) == 1, s.requests
        request = s.requests[0]
        assert request["messages"][-1] == {"role": "user", "content": PROMPT}, request["messages"]
        assert all(
            message.get("role") in ("system", "user", "assistant")
            for message in request["messages"]
        ), request["messages"]
        joined = "\n".join(str(message.get("content", "")) for message in request["messages"])
        for leaked in (CANARY, "ON_read_file_OK", "local_key", FILE_NAME, "/code"):
            assert leaked not in joined, (leaked, request["messages"])
        assert CANARY not in json.dumps(request, ensure_ascii=False), request
        s.read(.1)

        # Code Mode and its local store also persist across prompt traffic.
        after_code = (
            'const r=await tools.read_file({path:"' + FILE_NAME + '"});'
            'const kept=load("local_key")===r.text.trim();'
            'text("AFTER_"+kept+"_"+r.text)'
        )
        local_code(s, after_code, "AFTER_true")
        s.expect(CANARY)
        assert len(s.requests) == 1, s.requests
        s.read(.1)

        s.send("/code off\r")
        s.read(.15)
        assert len(s.requests) == 1, s.requests

        # Off clears committed state and denies the local bridge.
        off_code = (
            missing_read_probe()
            + 'const cleared=load("local_key")===undefined;'
            'text("OFF_"+t+"_"+status+"_"+cleared)'
        )
        local_code(s, off_code, "OFF_undefined_DENIED_true")
        assert len(s.requests) == 1, s.requests
        s.read(.1)

        s.send("/code on\r")
        s.read(.15)
        assert len(s.requests) == 1, s.requests

        # Re-enabling restores read_file but never resurrects cleared state.
        again_code = (
            'const r=await tools.read_file({path:"' + FILE_NAME + '"});'
            'const cleared=load("local_key")===undefined;'
            'text("AGAIN_"+Object.keys(tools).join(",")+"_"+'
            '(r.isError===false)+"_"+cleared+"_"+r.text)'
        )
        local_code(s, again_code, "AGAIN_read_file_true_true")
        s.expect(CANARY)
        assert len(s.requests) == 1, s.requests
        s.read(.1)

        s.send("/quit\r")
        assert s.finish(timeout=5) == 0, s.text[-900:]
        assert len(s.requests) == 1, s.requests


def check_broad_selection(selection):
    # Passed directly to execve: "*" is a literal quoted star, not a glob.
    with Chat(args=("--tools", selection), turns=[[BROAD_REPLY]], cols=120, rows=36) as s:
        (s.root / FILE_NAME).write_text(CANARY + "\n", encoding="utf-8")

        s.send("/code on\r")
        s.read(.15)
        assert len(s.requests) == 0, (selection, s.requests)

        broad_code = (
            missing_read_probe()
            + 'text("BROAD_"+t+"_"+status+"_"+Object.keys(tools).length)'
        )
        local_code(s, broad_code, "BROAD_undefined_DENIED_0")
        assert CANARY not in s.text, (selection, s.text[-900:])
        assert len(s.requests) == 0, (selection, s.requests)
        s.read(.1)

        # Broad native read_file exposure stays normal model tooling only.
        s.send("broad prompt\r")
        s.expect(BROAD_REPLY, timeout=8)
        s.expect_idle()
        assert len(s.requests) == 1, (selection, s.requests)
        names = tool_names(s.requests[0])
        assert "read_file" in names, (selection, names)
        assert "spawn_script" in names, (selection, names)
        assert CANARY not in json.dumps(s.requests[0], ensure_ascii=False), selection

        s.send("/quit\r")
        assert s.finish(timeout=5) == 0, (selection, s.text[-900:])
        assert len(s.requests) == 1, (selection, s.requests)


def check():
    check_manual_toggle()
    for selection in ("all", "*"):
        check_broad_selection(selection)


if __name__ == "__main__":
    check()
    print("OK: /code manual bridge follows on/off/on, stays local, clears state, "
          "and broad selections never mint read permissions")
