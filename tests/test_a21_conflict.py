import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    before = p.state()
    status, _ = p.api(
        "POST",
        "/_proxy/api/callers",
        {"name": "stale", "revision": before["revision"] + 1, "providers": ["openai"]},
    )
    assert status == 409, f"issue with a mismatched revision returned {status}, expected 409"

    after = p.state()
    assert after["revision"] == before["revision"], "rejected issue changed the revision"
    assert after["callers"] == before["callers"], "rejected issue changed the caller list"
