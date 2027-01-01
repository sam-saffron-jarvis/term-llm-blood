import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    p.stop()
    config = p.cfg.read_text()
    route = config.split("\nroutes:\n", 1)[1]
    disabled = route.replace("enabled: true", "enabled: false", 1)
    assert disabled != route, route
    enabled = route.replace("name: local", "name: alternate", 1).replace(
        "local_prefix: /local/", "local_prefix: /alternate/", 1
    )
    p.cfg.write_text(config.replace(route, disabled, 1).rstrip() + "\n" + enabled)
    p.start()

    token = p.issue(providers=["openai"])["token"]
    providers = p.discovery(token)["providers"]
    assert [provider["id"] for provider in providers] == ["openai"], providers
    mounts = [(route["name"], route["local_prefix"]) for route in providers[0]["routes"]]
    assert mounts == [("alternate", "/alternate/")], mounts
