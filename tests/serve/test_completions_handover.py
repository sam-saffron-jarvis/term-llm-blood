#!/usr/bin/env python3
"""Chat Completions never emits provisional text or attributes it to the replacement."""
import http.client
import json
import socket
import subprocess
import sys
import time

from refusal_fixture import Lab, WHY, answer, policy


def check(lab, rule, key, stream, success):
    lab.configure([policy(before=[{"type": "response.output_text.delta", "delta": "never publish"}])],
                  f"    on_refusal: {rule}\n", key=key, target=[answer("replacement answer")])
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {"HOME": str(lab.root), "XDG_CONFIG_HOME": str(lab.root), "XDG_DATA_HOME": str(lab.root), "PATH": "/usr/bin:/bin"}
    with subprocess.Popen([sys.argv[1], "--config", str(lab.config), "serve", "api", "--no-auth",
                           "--port", str(port), "--base-path", "/fixture"], cwd=lab.root, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True) as child:
        try:
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except ConnectionRefusedError:
                    assert child.poll() is None, child.stderr.read()
                    time.sleep(.025)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
            try:
                data = {"model": "fixture-model", "stream": stream,
                        "messages": [{"role": "user", "content": "original fixture prompt"}]}
                conn.request("POST", "/fixture/v1/chat/completions", json.dumps(data), {"Content-Type": "application/json"})
                with conn.getresponse() as reply:
                    raw = reply.read()
                    assert reply.status == (200 if success or stream else 400), (reply.status, raw)
            finally:
                conn.close()
        finally:
            child.terminate()
            child.wait(5)
    assert b"never publish" not in raw, raw
    if stream:
        assert raw.endswith(b"data: [DONE]\n\n"), raw
        chunks = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b"data: {")]
    else:
        chunks = [json.loads(raw)]
    if success:
        assert lab.sides == ["source", "target"], lab.requests
        assert all(row["model"] == "backup-model" for row in chunks), chunks
        assert b"replacement answer" in raw and b'"finish_reason":"stop"' in raw, raw
        assert lab.requests[0][1]["input"] == lab.requests[1][1]["input"], lab.requests
    else:
        assert lab.sides == ["source"], lab.requests
        assert WHY in chunks[-1]["error"]["message"], chunks
        assert ("refusal handover failed" in chunks[-1]["error"]["message"]) == (key == "''"), chunks


with Lab() as lab:
    for stream in (False, True):
        for rule, key, success in [("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False),
                                   ("backup", "''", False)]:
            check(lab, rule, key, stream, success)
print("OK: Completions attribute the replacement model and do not publish refused text")
