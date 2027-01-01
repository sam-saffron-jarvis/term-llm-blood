"""Exercise caller grant edits through the default proxy listener."""

import sys
from proxy_fixture import Proxy

CALLERS = "/_proxy/api/callers"
MODELS = "/local/models"


def check(binary):
    with Proxy(binary) as proxy:
        issued = proxy.issue("editable")
        caller_id = issued["caller"]["id"]
        token = issued["token"]

        def update(revision, providers):
            return proxy.api("PUT", CALLERS, {
                "id": caller_id, "revision": revision, "provider_changes": [{"id":"openai", "approved":bool(providers)}],
            })

        def check_grants(grants):
            caller = next(row for row in proxy.state()["callers"] if row["id"] == caller_id)
            assert caller["grants"] == grants and caller["revoked"] is False

        def allowed():
            status, models = proxy.api("GET", MODELS, token=token)
            assert status == 200, status
            assert models == {"data": [{"id": "tiny"}]}

        def denied():
            before = len(proxy.seen)
            status, _ = proxy.api("GET", MODELS, token=token)
            assert status in (401, 403), status
            assert len(proxy.seen) == before, "caller without grants reached upstream"

        allowed()
        original_revision = proxy.state()["revision"]
        status, result = update(original_revision, [])
        assert status == 200, status
        assert result.get("ok") is True
        check_grants([])
        denied()

        revision = proxy.state()["revision"]
        stale = original_revision if original_revision != revision else max(1, revision - 1)
        if stale == revision:
            stale += 1
        status, _ = update(stale, ["openai"])
        assert status == 409, status
        assert proxy.state()["revision"] == revision
        check_grants([])
        denied()

        proxy.stop()
        proxy.start()
        check_grants([])
        denied()
        status, result = update(proxy.state()["revision"], ["openai"])
        assert status == 200, status
        assert result.get("ok") is True
        check_grants(["local"])
        allowed()
        proxy.stop()
        proxy.start()
        check_grants(["local"])
        allowed()


if __name__ == "__main__":
    check(sys.argv[1])
