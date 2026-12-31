"""The operator's route model replaces or fills in the caller's model."""
import json
import sys

from proxy_fixture import Proxy


def main():
    proxy = Proxy(sys.argv[1])
    route_line = "    profile: openai\n"
    config = proxy.cfg.read_text()
    assert config.count(route_line) == 1
    proxy.cfg.write_text(config.replace(route_line, route_line + "    model: forced-model\n"))

    proxy.cfg.write_text(proxy.cfg.read_text().replace('profile: openai', 'profile: openai-decisions').replace('label: Local', 'label: Local, family: classification').replace('POST =/chat/completions','POST =/decisions'))
    with proxy:
        token = proxy.issue()["token"]
        messages = [
            {"role": "system", "content": "Answer briefly."},
            {"role": "user", "content": "Hello"},
        ]
        for case, body in (
            ("replace", {"model": "caller-model", "messages": messages}),
            ("fill", {"messages": messages}),
        ):
            start = len(proxy.seen)
            status, _ = proxy.api("POST", "/local/decisions", body, token=token)
            assert status == 200, (case, status)
            forwarded = [
                json.loads(raw)
                for method, path, _, raw in proxy.seen[start:]
                if (method, path) == ("POST", "/v1/decisions")
            ]
            expected = {"model": "forced-model", "messages": messages}
            assert forwarded == [expected], (case, forwarded)


if __name__ == "__main__":
    main()
