"""Check that a fresh footer returns without another keypress after a notice."""
import time
from footer_fixture import Footer

with Footer() as f:
    original = f.wait(lambda v: v.status == 'qwen3.5:9b')
    # Pinned Go cmdModel opens a picker; cmdPro(status) is a transient notice.
    f.send('/pro status\r')
    f.wait(lambda v: v.status == 'Pro mode: off (OpenAI API GPT-5.6 only)')
    start = time.monotonic()
    back = f.wait(lambda v: v.status == original.status, timeout=5)
    assert 2.5 < time.monotonic() - start < 4.5
    assert (back.x, back.y, back.visible) == (original.x, original.y, True)
    f.send('/clear\r')
    f.send('ready')
    f.wait(lambda v: v.status == original.status and v.lines[-3] == '❯ ready')
    assert not f.requests
