import sys
import time
from urllib.parse import urlencode

from proxy_fixture import Proxy


HISTORY = "/_proxy/api/requests"


def history(p, **filters):
    query = "?" + urlencode(filters) if filters else ""
    status, page = p.api("GET", HISTORY + query)
    assert status == 200, status
    return page["requests"]


with Proxy(sys.argv[1]) as p:
    p.stop()
    mappings, marker, route = p.cfg.read_text().partition("\nroutes:\n")
    assert marker and route.strip()
    mappings = mappings.replace("providers:\n", "providers:\n  alternate: {label: Alternate}\n", 1)
    alternate = (route.replace("- name: local", "- name: alternate", 1)
                 .replace("provider: openai", "provider: alternate", 1)
                 .replace("local_prefix: /local/", "local_prefix: /alternate/", 1))
    p.cfg.write_text(mappings + marker + route.rstrip("\n") + "\n" + alternate)
    p.start()

    first, second = [p.issue(name=name, providers=["openai", "alternate"])
                     for name in ("filter-first", "filter-second")]
    expected = set()
    for caller, method, route_name in ((first, "GET", "local"), (first, "POST", "alternate"),
                                       (second, "GET", "alternate"), (second, "POST", "local")):
        suffix, body = ("models", None) if method == "GET" else ("chat/completions", {"model": "tiny"})
        status, _ = p.api(method, f"/{route_name}/{suffix}", body, token=caller["token"])
        assert status == 200, (method, route_name, status)
        expected.add((caller["caller"]["id"], method, route_name, "complete"))

    # The client may receive the last body before its terminal history write.
    deadline = time.monotonic() + 3
    while True:
        rows = history(p)
        if len(rows) == 4 and all(row["outcome"] == "complete" for row in rows):
            break
        assert time.monotonic() < deadline, "four completed forwards did not appear in history"
        time.sleep(0.025)

    assert {(r["caller_id"], r["method"], r["route"], r["outcome"]) for r in rows} == expected
    assert len({r["id"] for r in rows if r["id"]}) == 4
    sequences = [r["seq"] for r in rows]
    assert sequences == sorted(set(sequences), reverse=True)
    for key, field in (("caller", "caller_id"), ("method", "method"), ("route", "route"),
                       ("outcome", "outcome"), ("id", "id")):
        for value in {r[field] for r in rows}:
            assert history(p, **{key: value}) == [r for r in rows if r[field] == value], (key, value)
    assert history(p, outcome="error") == []
    assert history(p, before=rows[1]["seq"]) == rows[2:]
    assert history(p, before=rows[-1]["seq"]) == []
    row = rows[1]
    assert history(p, caller=row["caller_id"], method=row["method"], route=row["route"],
                   outcome=row["outcome"], before=rows[0]["seq"]) == [row]
