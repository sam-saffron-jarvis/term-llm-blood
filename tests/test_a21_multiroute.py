import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    p.stop()
    config, route = p.cfg.read_text(encoding="utf-8").split("\nroutes:\n", 1)
    second_route = route.replace("- name: local\n", "- name: secondary\n", 1)
    second_route = second_route.replace("local_prefix: /local/", "local_prefix: /secondary/", 1)
    p.cfg.write_text(f"{config}\nroutes:\n{route.rstrip()}\n{second_route}", encoding="utf-8")
    p.start()

    token = p.issue()["token"]
    providers = p.discovery(token)["providers"]
    assert [provider["id"] for provider in providers] == ["openai"], providers
    mounts = [(route["name"], route["local_prefix"]) for route in providers[0]["routes"]]
    assert sorted(mounts) == [("local", "/local/"), ("secondary", "/secondary/")], mounts

    for _, prefix in mounts:
        status, body = p.api("GET", f"{prefix}models", token=token)
        assert (status, body) == (200, {"data": [{"id": "tiny"}]}), (prefix, status, body)
