#!/usr/bin/env python3
"""Health stays live during JSON and SSE inference, even before upstream headers."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import sys
import threading

from completions_fixture import Scenario, _respond

HEALTH = "/audit/healthz"
CHAT = "/audit/v1/chat/completions"
TOKEN = "a49-synthetic-probe-token"


def probe(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request(method, path, body, headers or {})
        with conn.getresponse() as response:
            return response.status, response.read()
    finally:
        conn.close()


def check(binary, stream):
    entered = threading.Event()
    release = threading.Event()

    def gated(handler, body):
        entered.set()
        if release.wait(8):
            _respond(handler, body)

    auth = {"Authorization": f"Bearer {TOKEN}"}
    prompt = {"model": "tiny", "stream": stream,
              "messages": [{"role": "user", "content": "held completion"}]}
    with Scenario(binary, flags=("--token", TOKEN), respond=gated) as scenario:
        with ThreadPoolExecutor(max_workers=1) as caller:
            completion = caller.submit(scenario.request, "POST", CHAT, prompt, auth)
            try:
                assert entered.wait(3), "upstream did not receive completion"
                status, body = probe(scenario.port, "GET", HEALTH)
                assert status == 200 and json.loads(body) == {"status": "ok"}
                assert probe(scenario.port, "HEAD", HEALTH) == (200, b"")
                # Pumping the HTTP listener must not admit a second inference.
                status, _ = probe(scenario.port, "POST", CHAT, json.dumps(prompt),
                                  {**auth, "Content-Type": "application/json"})
                assert status == 409
                assert not completion.done(), "completion finished before fixture release"
                assert len(scenario.posts) == 1
            finally:
                release.set()
            status, _, body = completion.result(timeout=4)
        assert status == 200
        if stream:
            frames = [line[6:] for line in body.splitlines() if line.startswith(b"data: ")]
            assert frames[-1] == b"[DONE]"
            choices = [json.loads(frame)["choices"][0] for frame in frames[:-1]]
            assert "".join(choice["delta"].get("content", "") for choice in choices) == "hello world"
            assert choices[-1]["finish_reason"] == "stop"
        else:
            assert json.loads(body)["choices"][0]["message"]["content"] == "hello world"
        assert len(scenario.posts) == 1


if __name__ == "__main__":
    for stream in (False, True):
        check(sys.argv[1], stream)
    print("OK: anonymous GET and HEAD health during gated JSON and SSE, with one inference at a time")
