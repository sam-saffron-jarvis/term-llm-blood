"""Exercise explicit route grants on the default proxy path."""

import sys

from proxy_fixture import Proxy


if __name__ == "__main__":
    with Proxy(sys.argv[1]) as proxy:
        callers = "/_proxy/api/callers"
        revision = proxy.state()["revision"]
        name = "a31-manual"
        status, issued = proxy.api("POST", callers, {
            "name": name, "revision": revision, "grants": ["local"],
        })
        assert status == 201, status
        assert issued["caller"]["grants"] == ["local"]

        for label, grants in (("provider-as-route", ["openai"]),
                              ("duplicate-route", ["local", "local"])):
            status, _ = proxy.api("POST", callers, {
                "name": label, "revision": revision, "grants": grants,
            })
            assert status == 400, (label, status)

        status, models = proxy.api("GET", "/local/models", token=issued["token"])
        assert status == 200, status
        assert models == {"data": [{"id": "tiny"}]}
        assert [(method, path) for method, path, _, _ in proxy.seen] == [
            ("GET", "/v1/models"),
        ]
