"""Successful Ollama replies must not expose reflected PNG attachment bytes."""

import base64
import json
import sys

from ask_images_fixture import PROMPT, fixture, png


URL_PREFIX = "data:image/png;base64,"
PREFACE = "A39 safe preface: 雪. "
LOOKALIKE = "data:image/png;base64,iVBO"
DIAGNOSTIC = "provider echoed PNG data in assistant text"


def sse(parts):
    events = [dict(delta={"content": part}, finish_reason=None) for part in parts]
    events.append(dict(delta={}, finish_reason="stop"))
    return b"".join(b"data: " + json.dumps({"choices": [event]}).encode("ascii") + b"\n\n"
                    for event in events) + b"data: [DONE]\n\n", "text/event-stream"


def run(binary, kind, json_mode):
    image = png()
    encoded = base64.b64encode(image).decode("ascii")
    url = URL_PREFIX + encoded
    reflected = []

    def reply(request):
        user, = (message for message in request["messages"] if message["role"] == "user")
        text, picture = user["content"]
        reflected_url = picture["image_url"]["url"]
        reflected.append((text, picture["type"], reflected_url))
        if kind == "object":
            answer = {"choices": [{"message": {"role": "assistant", "content": reflected_url},
                                   "finish_reason": "stop"}]}
            return json.dumps(answer).encode("ascii"), "application/json"
        if kind == "ordinary":
            # A disproved match and a still-pending suffix at [DONE] must both
            # print unchanged. The first event must still publish the preface.
            return sse([PREFACE + LOOKALIKE, " (not an image). ", "iVBO"])
        if kind == "bare":
            return sse([PREFACE + reflected_url[len(URL_PREFIX):len(URL_PREFIX) + 7],
                        reflected_url[len(URL_PREFIX) + 7:]])
        if kind == "literal":
            return sse([PREFACE, reflected_url])
        # Split both the URL scheme and the PNG marker across SSE events.
        end = len(URL_PREFIX) + 6
        return sse([PREFACE + reflected_url[:8], reflected_url[8:end], reflected_url[end:]])

    with fixture(binary, compatible_reply=reply) as case:
        opts = ("--json",) if json_mode else ()
        result = case.ask(*opts, stdin=image)
        assert case.attempts == [("POST", "/v1/chat/completions")], "missing or repeated inference"
        assert len(case.requests) == 1 and case.requests[0][1]["stream"] is True
    assert reflected == [({"type": "text", "text": PROMPT}, "image_url", url)], "wrong reflected request"
    records = [json.loads(line) for line in result.stdout.splitlines()] if json_mode else []
    deltas = [r["text"] for r in records if r["type"] == "text.delta"]
    visible = "".join(deltas) if json_mode else result.stdout.decode("utf-8")
    if kind == "ordinary":
        expected = PREFACE + LOOKALIKE + " (not an image). iVBO"
        assert result.returncode == 0
        assert visible == (expected if json_mode else expected + "\n")
        if json_mode:
            assert deltas[0] == PREFACE, "safe ordinary text did not stream before the pending suffix"
        return
    assert result.returncode > 0, "expected rejection of echoed image"
    combined = result.stdout + result.stderr
    assert DIAGNOSTIC.encode() in combined, "expected local PNG echo diagnostic"
    assert url.encode() not in combined and encoded.encode() not in combined
    # Check decoded deltas as well: formatting across JSON records must not
    # hide a leak of the URL prefix or leading bytes of the encoded screenshot.
    assert visible == (PREFACE if json_mode and kind != "object" else ""), "reflected text escaped the guard"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_images_reply.py /absolute/path/to/term-llm")
    for mode in (False, True):
        for shape in ("literal", "split", "bare", "object", "ordinary"):
            run(sys.argv[1], shape, mode)
    print("OK: PNG replies reject literal, split, bare and JSON attachment echoes; ordinary output streams")
