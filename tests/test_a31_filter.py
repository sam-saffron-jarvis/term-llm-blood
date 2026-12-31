import json
import sys
import time

from proxy_fixture import Proxy


HISTORY = "/_proxy/api/requests"


def history(proxy, query=""):
    status, page = proxy.api("GET", HISTORY + ("?" + query if query else ""))
    assert status == 200, status
    return page["requests"]


with Proxy(sys.argv[1]) as p:
    caller = p.issue(name="a31-filter")
    token = caller["token"]
    assert p.api("GET", "/local/models", token=token)[0] == 200
    body = {"model": "tiny", "messages": [{"role": "user", "content": "filter-body-marker"}]}
    assert p.api("POST", "/local/chat/completions", body, token=token)[0] == 200

    deadline = time.monotonic() + 5
    while True:
        rows = history(p)
        if len(rows) == 2 and all(row["outcome"] == "complete" for row in rows):
            break
        assert time.monotonic() < deadline, "completed requests did not appear in history"
        time.sleep(0.025)

    assert {row["method"] for row in rows} == {"GET", "POST"}
    for row in rows:
        assert row["caller_id"] == caller["caller"]["id"]
        assert row["caller_name"] == "a31-filter"
        assert row["route"] == "local" and row["local_prefix"] == "/local/"
        assert row["provider_id"] == "openai" and row["status"] == 200
        assert row["id"] and row["seq"] > 0
    serialized = json.dumps(rows)
    for private in (token, p.admin, p.key, "filter-body-marker"):
        assert private not in serialized, "history leaked private input"

    get = next(row for row in rows if row["method"] == "GET")
    assert get["path"].rsplit("/", 1)[-1] == "models"
    assert history(p, "route=local&method=GET") == [get]
    encoded = "%72oute=l%6fcal&m%65thod=%47%45%54"
    assert history(p, encoded) == [get]
    assert history(p, "route=missing&method=GET") == []
    assert history(p, f"{encoded}&before={get['seq'] + 1}") == [get]
    assert history(p, f"{encoded}&before={get['seq']}") == []

    for query in ("before=", "before=0", "before=-1", "before=%2B1", "before=1x",
                  "before=9223372036854775808", "before=%", "before=%00",
                  "route=local&unknown=1", "route=local&%72oute=local"):
        status, _ = p.api("GET", HISTORY + "?" + query)
        assert status == 400, (query, status)

    for unauthorized in ("", token):
        status, _ = p.api("GET", HISTORY + "?" + encoded, token=unauthorized)
        assert status in (401, 403), status
    stamp = get['started']
    assert get in history(p,f'since={stamp}&until={stamp}')
    assert get not in history(p,f'since={stamp+1}')
    assert get not in history(p,f'until={stamp-1}')
    assert p.api('GET', HISTORY+'?until=9223372036854775808')[0]==400
