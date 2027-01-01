#!/usr/bin/env python3
"""Exercise Code Mode call and aggregate reply byte budgets.

Run: python3 -B tests/codemode/test_read_bridge_call_budget.py ./term-llm
"""

import re

from chat_driver import Chat


TINY_FILE = "call-budget-tiny.txt"
TINY_BODY = "tiny-budget-payload"
LARGE_FILE = "call-budget-large.txt"
# One deterministic ASCII line large enough to be capped by the reply byte
# limit, but well below the native read_file 50 KiB output cap.
LARGE_BODY = "0123456789abcdef" * 1024

BOUND = r"limit|budget|exceed|too[ _-]*many"


def hop_script():
    return (
        'let ok=0,native="",bound="";'
        'for(let i=0;i<17;i++){'
        'try{'
        'const r=await tools.read_file({path:"' + TINY_FILE + '"});'
        'if(!r||r.isError||r.timedOut||typeof r.text!=="string"||'
        'r.text.length===0||!r.text.includes("' + TINY_BODY + '")){'
        'native="unexpected read result";break;'
        '}'
        'ok++;'
        '}catch(e){bound=String((e&&e.message)||e);break;}'
        '}'
        'text("HOP_"+"OK:"+ok);'
        'text("HOP_"+"BOUND:"+(/' + BOUND + '/i.test(bound)?"yes":"no"));'
        'text("HOP_"+"NATIVE:"+(native?"yes":"no"));'
        'text("HOP_"+"MSG:"+bound.replace(/\\s+/g," ").slice(0,160));'
        'text("HOP_"+"END");'
    )


def large_script():
    return (
        'let ok=0,native="",bound="";'
        'for(let i=0;i<16;i++){'
        'try{'
        'const r=await tools.read_file({path:"' + LARGE_FILE + '"});'
        'if(!r||r.isError||r.timedOut||typeof r.text!=="string"||'
        'r.text.length===0){native="unexpected read result";break;}'
        'if(r.text.length>8192){native="reply text exceeds 8192";break;}'
        'ok++;'
        '}catch(e){bound=String((e&&e.message)||e);break;}'
        '}'
        'let again=false;'
        'try{await tools.read_file({path:"' + TINY_FILE + '"})}'
        'catch(e){again=/' + BOUND + '/i.test(e.message)}'
        'text("LARGE_"+"OK:"+ok);'
        'text("LARGE_"+"BOUND:"+(/' + BOUND + '/i.test(bound)&&again?"yes":"no"));'
        'text("LARGE_"+"NATIVE:"+(native?"yes":"no"));'
        'text("LARGE_"+"MSG:"+bound.replace(/\\s+/g," ").slice(0,160));'
        'text("LARGE_"+"END");'
    )


def fresh_script(label):
    return (
        'const r=await tools.read_file({path:"' + TINY_FILE + '"});'
        'const good=!!r&&!r.isError&&!r.timedOut&&typeof r.text==="string"&&'
        'r.text.includes("' + TINY_BODY + '");'
        'text("FRE"+"SH' + label + ':"+(good?"OK":"BAD"));'
    )


def count(marker, raw):
    match = re.search(re.escape(marker) + r"(\d+)", raw)
    assert match, raw[-1200:]
    return int(match.group(1))


def check():
    # spawn_script enables Code Mode; read_file is then admitted to its bridge.
    # Local /code cells make no model request.
    with Chat(args=("--tools", "spawn_script,read_file"), turns=[], gap=0,
              cols=120, rows=36) as chat:
        (chat.root / TINY_FILE).write_text(TINY_BODY, encoding="utf-8")
        (chat.root / LARGE_FILE).write_text(LARGE_BODY, encoding="utf-8")

        # The first cell gets exactly 16 tiny hops; the 17th rejects. Markers
        # are split in the echoed JS so only runtime output satisfies expect().
        chat.send("/code " + hop_script() + "\r")
        chat.expect("HOP_END", timeout=10)
        assert count("HOP_OK:", chat.text) == 16, chat.text[-1200:]
        assert "HOP_BOUND:yes" in chat.text, chat.text[-1200:]
        assert "HOP_NATIVE:no" in chat.text, chat.text[-1200:]

        # A fresh cell has its own call budget after the first cell hit its cap.
        chat.send("/code " + fresh_script("1") + "\r")
        chat.expect("FRESH1:OK", timeout=10)

        # Large deterministic reads consume the per-cell aggregate reply byte
        # limit before the 16-hop cap. Catch that bound error inside the cell.
        chat.send("/code " + large_script() + "\r")
        chat.expect("LARGE_END", timeout=10)
        large_ok = count("LARGE_OK:", chat.text)
        assert 0 < large_ok < 16, (large_ok, chat.text[-1200:])
        assert "LARGE_BOUND:yes" in chat.text, chat.text[-1200:]
        assert "LARGE_NATIVE:no" in chat.text, chat.text[-1200:]

        # The reply-byte budget is per cell, not a poisoned session-wide total.
        chat.send("/code " + fresh_script("2") + "\r")
        chat.expect("FRESH2:OK", timeout=10)

        assert len(chat.requests) == 0, chat.requests
        assert chat.quit() == 0, chat.text[-900:]

    print("OK: Code Mode enforces 16 hops and aggregate reply bytes per cell")


if __name__ == "__main__":
    check()
