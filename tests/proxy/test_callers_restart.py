"""An issued caller can use the same route and discovery after a proxy restart."""

import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    token = p.issue(name="restart-caller")["token"]
    expected_models = (200, {"data": [{"id": "tiny"}]})
    assert p.api("GET", "/local/models", token=token) == expected_models
    discovery = p.discovery(token)

    p.stop()
    p.start()

    assert p.discovery(token) == discovery, "caller discovery changed after restart"
    assert p.api("GET", "/local/models", token=token) == expected_models
