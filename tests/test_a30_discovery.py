"""Compare discovery and caller grant behavior with the legacy listener."""

import sys

from proxy_fixture import Proxy

CALLERS = "/_proxy/api/callers"
DISCOVERY = "/_proxy/client/v2/providers"
MODELS = "/local/models"
CHAT = "/local/chat/completions"
PROMPT = {"model": "tiny", "messages": [{"role": "user", "content": "hello"}]}


def caller_state(p, caller_id):
    return next(row for row in p.state()["callers"] if row["id"] == caller_id)


def issue(p, name):
    status, result = p.api("POST", CALLERS, {
        "name": name, "revision": p.state()["revision"], "providers": ["openai"],
    })
    assert status == 201, f"caller issuance returned {status}"
    caller = result["caller"]
    assert caller["name"] == name and caller["grants"] == ["local"]
    return caller["id"], result["token"]


def check(binary, native):
    p = Proxy(binary)
    if native:
        p.env['TERM_PROXY_NATIVE'] = '1'
    with p:
        assert p.state()["callers"] == []
        victim_id, victim = issue(p, "revoke-me")
        survivor_id, survivor = issue(p, "keep-me")
        for caller_id in (victim_id, survivor_id):
            row = caller_state(p, caller_id)
            assert row["revoked"] is False and row["grants"] == ["local"]
        before = p.discovery(survivor)
        assert p.discovery(victim) == before
        assert [(provider["id"], [(r["name"], r["local_prefix"]) for r in provider["routes"]])
                for provider in before["providers"]] == [("openai", [("local", "/local/")])]
        assert p.api("GET", MODELS, token=victim) == (200, {"data": [{"id": "tiny"}]})
        assert p.api("POST", CHAT, PROMPT, token=victim) == (200, {"echo": PROMPT})

        assert p.api("DELETE", CALLERS, {"id": victim_id})[0] == 200
        assert caller_state(p, victim_id)["revoked"] is True
        seen = len(p.seen)
        for method, path, body in (("GET", DISCOVERY, None), ("GET", MODELS, None),
                                   ("POST", CHAT, PROMPT)):
            status, _ = p.api(method, path, body, token=victim)
            assert status == 401, f"revoked caller: {method} {path} returned {status}"
        assert len(p.seen) == seen, "a revoked caller reached the upstream"

        row = caller_state(p, survivor_id)
        after = p.discovery(survivor)
        assert row["revoked"] is False and row["grants"] == ["local"]
        assert p.api("GET", MODELS, token=survivor) == (200, {"data": [{"id": "tiny"}]})
        # Revisions belong to the individual fixture; compare the discovery payload.
        del before["revision"], after["revision"]
        assert before == after, "revocation changed another caller's discovery"
        return row["grants"], after


if __name__ == "__main__":
    legacy = check(sys.argv[1], native=False)
    assert check(sys.argv[1], native=True) == legacy, "native grants/discovery differ from legacy"
