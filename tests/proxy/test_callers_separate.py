import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    p.stop()
    config = p.cfg.read_text()
    mappings, marker, route = config.partition("\nroutes:\n")
    assert marker and route.strip()
    mappings = mappings.replace("providers:\n", "providers:\n  alternate: {label: Alternate}\n", 1)
    alternate = (
        route.replace("- name: local", "- name: alternate", 1)
        .replace("provider: openai", "provider: alternate", 1)
        .replace("local_prefix: /local/", "local_prefix: /alternate/", 1)
    )
    p.cfg.write_text(mappings + marker + route.rstrip("\n") + "\n" + alternate)
    p.start()

    local = p.issue(name="local-caller", providers=["openai"])
    alternate = p.issue(name="alternate-caller", providers=["alternate"])
    for caller, provider_id, route_name in (
        (local, "openai", "local"),
        (alternate, "alternate", "alternate"),
    ):
        providers = p.discovery(caller["token"])["providers"]
        assert [provider["id"] for provider in providers] == [provider_id]
        routes = [(route["name"], route["local_prefix"]) for route in providers[0]["routes"]]
        assert routes == [(route_name, f"/{route_name}/")]
