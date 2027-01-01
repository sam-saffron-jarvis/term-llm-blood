#!/usr/bin/env python3
"""Check SSE Unicode and CRLF across HTTP chunks with the exec help PTY."""

import json

from info_viewer_driver import Info


def event(content=None):
    choice = dict(index=0, delta={} if content is None else {"content": content},
                  finish_reason="stop" if content is None else None)
    body = json.dumps(dict(object="chat.completion.chunk", choices=[choice]),
                      ensure_ascii=False)
    return f"data: {body}\r\n\r\n".encode("utf-8")


first = "Voyage: café 雪 🦊."
second = "Retour: résumé 東京."
frame = event(first)
# Cut inside each UTF-8 scalar (2, 3, and 4 bytes), then between the
# carriage return and line feed of both SSE line endings. In chunked mode
# each part below gets its own HTTP chunk and is sent separately.
cuts = [frame.index(char.encode("utf-8")) + 1 for char in "é雪🦊"]
cuts += [len(frame) - 3, len(frame) - 1]
raw = [frame[a:b] for a, b in zip([0, *cuts], [*cuts, len(frame)])]
raw += [event("\n\n" + second), event(), b"data: [DONE]\r", b"\n\r", b"\n"]

with Info(raw=raw, framing="chunked") as s:
    s.open()
    s.expect(first)
    s.expect(second)
    s.expect("q/Esc/Enter to exit")
    s.leave()
    s.send("q")
    assert s.finish() == 0, s.text
    assert "\ufffd" not in s.raw.decode("utf-8"), s.text

print("OK: split UTF-8 scalars and CRLF SSE delimiters render intact")
