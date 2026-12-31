import sys

from web_fixture import Web


if __name__ == "__main__":
    with Web(sys.argv[1], "--token", "demotoken", auth=True) as w:
        for headers, expected, case in (
            ({}, 401, "missing authorization"),
            ({"Authorization": "Bearer wrongtoken"}, 401, "wrong token"),
            ({"Authorization": "Basic demotoken"}, 401, "wrong scheme"),
            ({"Authorization": "Bearer demotoken"}, 200, "valid bearer"),
        ):
            status, _, _ = w.get("/ui/v1/models", headers=headers)
            assert status == expected, f"{case}: expected {expected}, got {status}"
