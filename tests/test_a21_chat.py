import json
import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    token = p.issue()["token"]
    payload = {
        "model": "tiny",
        "messages": [{"role": "user", "content": "Café — こんにちは 🌏"}],
        "metadata": {"labels": ["été", {"nested": [0, None, False]}]},
        "stream": False,
    }
    before = len(p.seen)
    status, reply = p.api("POST", "/local/chat/completions", body=payload, token=token)
    assert status == 200, (status, reply)
    assert reply == {"echo": payload}, reply

    requests = p.seen[before:]
    assert len(requests) == 1, len(requests)
    method, path, _, raw_body = requests[0]
    assert (method, path) == ("POST", "/v1/chat/completions"), (method, path)
    recorded = json.loads(raw_body)
    assert recorded == payload, recorded
