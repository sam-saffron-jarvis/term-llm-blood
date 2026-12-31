import sys

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as p:
        revoked = p.issue(name="revoked-client")
        remaining = p.issue(name="remaining-client")
        models = "/local/models"
        expected = {"data": [{"id": "tiny"}]}

        for client in (revoked, remaining):
            assert p.api("GET", models, token=client["token"]) == (200, expected)

        assert p.api("DELETE", "/_proxy/api/callers", {"id": revoked["caller"]["id"]}) == (
            200, {"ok": True}
        )

        for path in ("/_proxy/client/v2/providers", models):
            status, _ = p.api("GET", path, token=revoked["token"])
            assert status == 401, (path, status)

        status, _ = p.api("GET", "/_proxy/client/v2/providers", token=remaining["token"])
        assert status == 200, status
        assert p.api("GET", models, token=remaining["token"]) == (200, expected)


if __name__ == "__main__":
    main(sys.argv[1])
