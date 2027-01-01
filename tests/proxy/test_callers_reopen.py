import sys

from proxy_fixture import Proxy


if __name__ == "__main__":
    with Proxy(sys.argv[1]) as p:
        callers = "/_proxy/api/callers"
        discovery = "/_proxy/client/v2/providers"
        models = "/local/models"
        issued = p.issue(name="to-revoke")
        caller_id = issued["caller"]["id"]
        token = issued["token"]
        active = p.issue(name="keep-active")["token"]

        status, _ = p.api("GET", models, token=token)
        assert status == 200, f"caller could not use models before revocation: {status}"
        status, _ = p.api("DELETE", callers, {"id": caller_id})
        assert status == 200, f"caller revocation failed: {status}"
        status, _ = p.api("GET", discovery, token=token)
        assert status == 401, f"revoked caller discovery returned {status}"

        p.stop()
        p.start()

        records = [row for row in p.state()["callers"] if row["id"] == caller_id]
        assert len(records) == 1 and records[0]["revoked"] is True, "revocation was not persisted"
        for endpoint in (discovery, models):
            status, _ = p.api("GET", endpoint, token=token)
            assert status == 401, f"revoked caller got {status} from {endpoint} after restart"
        status, _ = p.api("GET", models, token=active)
        assert status == 200, f"unrevoked caller could not use models after restart: {status}"
