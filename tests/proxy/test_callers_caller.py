import sys

from proxy_fixture import Proxy


def main():
    with Proxy(sys.argv[1]) as p:
        names = ("first-caller", "second-caller")
        first, second = [p.issue(name=name, providers=["openai"]) for name in names]
        assert first["caller"]["id"] and second["caller"]["id"]
        assert first["caller"]["id"] != second["caller"]["id"], "caller IDs must differ"
        assert first["token"] and second["token"]
        assert first["token"] != second["token"], "caller tokens must differ"

        # Exercise both tokens after both callers have been registered.
        for name, issued in zip(names, (first, second)):
            assert issued["caller"]["name"] == name
            status, response = p.api("GET", "/local/models", token=issued["token"])
            assert status == 200, f"{name}: expected HTTP 200, got {status}"
            assert response == {"data": [{"id": "tiny"}]}, name


if __name__ == "__main__":
    main()
