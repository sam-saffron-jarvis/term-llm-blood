import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    p.stop()
    config, route = p.cfg.read_text(encoding="utf-8").split("\nroutes:\n", 1)
    config = config.replace("providers:\n", "providers:\n  alternate: {label: Alternate}\n", 1)
    second_route = (
        route.replace("- name: local\n", "- name: secondary\n", 1)
        .replace("provider: openai", "provider: alternate", 1)
        .replace("local_prefix: /local/", "local_prefix: /secondary/", 1)
        .replace("/v1\n", "/alternate/v1\n", 1)
    )
    p.cfg.write_text(f"{config}\nroutes:\n{route.rstrip()}\n{second_route}", encoding="utf-8")
    p.start()

    namespaces = [("openai", "local", "/v1"), ("alternate", "secondary", "/alternate/v1")]
    for provider_id, route_name, upstream_prefix in namespaces:
        token = p.issue(name=f"{route_name}-caller", providers=[provider_id])["token"]
        providers = p.discovery(token)["providers"]
        assert [provider["id"] for provider in providers] == [provider_id]
        mounts = [(r["name"], r["local_prefix"]) for r in providers[0]["routes"]]
        assert mounts == [(route_name, f"/{route_name}/")]

        before = len(p.seen)
        status, body = p.api("GET", f"/{route_name}/models", token=token)
        assert status == 200 and body == {"data": [{"id": "tiny"}]}, (route_name, status)
        assert len(p.seen) == before + 1, "expected one upstream request"
        method, path, headers, _ = p.seen[before]
        assert (method, path) == ("GET", f"{upstream_prefix}/models")
        assert {k.lower(): v for k, v in headers.items()}.get("authorization") == f"Bearer {p.key}"
        assert not any(p.admin in value or token in value for value in headers.values()), "proxy credential leaked"

        other = "secondary" if route_name == "local" else "local"
        status, _ = p.api("GET", f"/{other}/models", token=token)
        assert status in (401, 403), (other, status)
        status, _ = p.api("GET", f"/{route_name}/models")  # Fixture default is the admin token.
        assert status in (401, 403), (route_name, status)
        assert len(p.seen) == before + 1, "rejected request reached upstream"
    who = p.issue(name='multiple', providers=['openai', 'alternate'])
    change={'id':'openai','approved':False}
    def update(changes):
        return p.api('PUT','/_proxy/api/callers',{'id':who['caller']['id'],'revision':p.state()['revision'],'provider_changes':changes})[0]
    assert update([change,change])==400
    assert update([change,{'id':'unknown','approved':True}])==400
    assert p.api('GET','/local/models',token=who['token'])[0]==200
    assert update([change])==200
    assert p.api('GET','/local/models',token=who['token'])[0]==403
    assert p.api('GET','/secondary/models',token=who['token'])[0]==200
