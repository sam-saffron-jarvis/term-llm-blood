"""Blood API-only bearer authentication and browser ingress regression."""

import json
import sys

from completions_fixture import Scenario


BASE = "/audit"
HEALTH = BASE + "/healthz"
MODELS = BASE + "/v1/models"
PROVIDERS = BASE + "/v1/providers"
COMPLETIONS = BASE + "/v1/chat/completions"
TOKEN = "a49-synthetic-bearer-A"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
WRONG = {"Authorization": "Bearer a49-synthetic-bearer-B"}
COOKIE = {"Cookie": f"term_llm_token={TOKEN}"}
METADATA = ((MODELS, "id", "tiny"), (PROVIDERS, "name", "ollama"))
DENIED_BODY = {"messages": [{"role": "user", "content": "denied prompt"}]}
ALLOWED_BODY = {"messages": [{"role": "user", "content": "admitted prompt"}]}


def check_health(app):
    for method in ("GET", "HEAD"):
        status, headers, body = app.request(method, HEALTH)
        assert status == 200, (method, status)
        assert "set-cookie" not in headers, method
        if method == "GET":
            assert json.loads(body) == {"status": "ok"}
        else:
            assert not body, "HEAD health returned a body"


def check_denied(app, case, headers, expected, *, gate_health=False):
    for path, _, _ in METADATA:
        status, _, _ = app.request("GET", path, headers=headers)
        assert status == expected, (case, path, status)
    if gate_health:
        status, _, _ = app.request("GET", HEALTH, headers=headers)
        assert status == expected, (case, HEALTH, status)
    status, _, _ = app.request("POST", COMPLETIONS, DENIED_BODY, headers=headers)
    assert status == expected, (case, COMPLETIONS, status)
    assert len(app.posts) == 0, (case, "denied request reached upstream")


def check_admitted(app):
    for path, key, expected in METADATA:
        status, _, body = app.request("GET", path, headers=BEARER)
        assert status == 200, (path, status)
        catalog = json.loads(body)
        assert catalog["object"] == "list", path
        assert any(row[key] == expected for row in catalog["data"]), path
    assert len(app.posts) == 0, "metadata triggered inference"

    host = f"127.0.0.1:{app.port}"
    same_origin = {
        **BEARER,
        "Host": host,
        "Origin": f"http://{host}",
        "Sec-Fetch-Site": "same-origin",
    }
    status, _, body = app.request("POST", COMPLETIONS, ALLOWED_BODY, headers=same_origin)
    assert status == 200, (COMPLETIONS, status)
    answer = json.loads(body)
    assert answer["model"] == "tiny"
    choice, = answer["choices"]
    assert choice["message"] == {"role": "assistant", "content": "hello world"}
    assert choice["finish_reason"] == "stop"
    assert len(app.posts) == 1, "only the admitted completion may reach upstream"
    assert ALLOWED_BODY["messages"][0] in app.posts[0]["messages"]


def main(binary):
    with Scenario(binary, modes=("api",), base=BASE, flags=("--token", TOKEN)) as app:
        check_health(app)
        for case, headers in (
            ("missing bearer", {}),
            ("incorrect bearer", WRONG),
            ("cookie without bearer", COOKIE),
            ("cookie with incorrect bearer", {**COOKIE, **WRONG}),
        ):
            check_denied(app, case, headers, 401)
        for name, value in (
            ("Host", "unexpected.invalid"),
            ("Origin", "http://unexpected.invalid"),
            ("Sec-Fetch-Site", "cross-site"),
        ):
            check_denied(app, name, {**BEARER, name: value}, 403, gate_health=True)
        check_admitted(app)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_completions_auth.py /absolute/term-llm")
    main(sys.argv[1])
