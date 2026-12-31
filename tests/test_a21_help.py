import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    seen = list(p.seen)

    proxy = p.cli("--help")
    assert proxy.returncode == 0, proxy
    for text in ("serve proxy", "health", "--port", "--auth", "--admin-token-file",
                 "--state-dir", "--config"):
        assert text in proxy.stdout, (text, proxy.stdout)

    health = p.cli("health", "--help")
    assert health.returncode == 0, health
    assert "serve proxy health" in health.stdout, health.stdout
    assert health.stdout != proxy.stdout, health.stdout

    assert p.seen == seen, "Help unexpectedly contacted the upstream"
