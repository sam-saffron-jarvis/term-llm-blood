#!/usr/bin/env python3
"""Swarm pins one discovered mount for every child on a loopback proxy.

The synthetic discovery endpoint would advertise a different valid mount on a
second GET. A swarm must discover once, pin that admitted mount in every
child, and POST only there with the fixture bearer and medium model effort:
no rediscovery, no retry, no prompt leakage to other routes, and no
credential in any receipt.

Run with python3 -B tests/swarm/test_swarm_route.py ./term-llm.
"""

import json
import subprocess
import sys
import threading
import time
import urllib.request

from swarm_fixture import DISCOVERY_PATH, MODEL, SwarmFixture


# The fixture admits POSTs at its fixed mount (fx.prefix/fx.path). The trap
# discovery would switch to this distinct, equally valid mount on a second GET.
ALTERNATE = "/fixture/swarm/alternate/"
WIRE_MODEL = "gpt-6.2-sol"
EFFORT = "medium"
MEMBERS = ("alpha", "bravo", "charlie")
PROMPTS = {name: f"route-proof-prompt-{name}-9d41" for name in MEMBERS}
ANSWERS = {name: f"route-proof-answer-{name}" for name in MEMBERS}
ROSTER = "export default " + json.dumps({
    "agents": [
        {"agent": "developer", "prompt": PROMPTS[name]} for name in MEMBERS
    ],
    "tools": [],
}) + ";\n"
GATE_TIMEOUT = 12
PROCESS_TIMEOUT = 12
RECEIPT_KEYS = {"id", "agent", "provider", "model", "output", "error"}


def discovery_document(prefix, revision):
    return {
        "revision": revision,
        "providers": [{
            "id": "chatgpt",
            "family": "inference",
            "routes": [{
                "name": "chatgpt",
                "profile": "chatgpt",
                "local_prefix": prefix,
                "websocket": True,
            }],
        }],
    }


def route_prefix(document):
    providers = document.get("providers")
    assert isinstance(providers, list), document
    routes = [
        route
        for provider in providers
        if provider.get("id") == "chatgpt"
        for route in provider.get("routes", [])
        if route.get("profile") == "chatgpt"
    ]
    assert len(routes) == 1, document
    return routes[0].get("local_prefix")


def wait_for_gate(event, process, timeout):
    deadline = time.monotonic() + timeout
    while not event.wait(0.05):
        if process.poll() is not None or time.monotonic() >= deadline:
            break
    return event.is_set()


def run_swarm(binary):
    release = threading.Event()
    all_waiting = threading.Event()
    lock = threading.Lock()
    held = [0]
    replies = [0]
    prompt_hits = {name: 0 for name in MEMBERS}
    anomalies = []
    served = []

    def changing_discovery(get_index):
        # GET 0 admits the fixture mount; any later GET advertises ALTERNATE.
        assert isinstance(get_index, int) and get_index >= 0, get_index
        prefix = admitted if get_index == 0 else ALTERNATE
        document = discovery_document(prefix, 1 if get_index == 0 else 2)
        with lock:
            served.append(document)
        return document

    def reply(body, index):
        wire = json.dumps(body, ensure_ascii=False)
        matches = [name for name in MEMBERS if PROMPTS[name] in wire]
        with lock:
            replies[0] += 1
            if len(matches) != 1:
                anomalies.append(("prompt isolation", index, matches))
            else:
                prompt_hits[matches[0]] += 1
                held[0] += 1
                if held[0] == len(MEMBERS):
                    all_waiting.set()
        if len(matches) != 1:
            return 400, "expected exactly one roster prompt"
        try:
            if not release.wait(timeout=20):
                with lock:
                    anomalies.append(("release deadline", index, matches[0]))
                return 500, "fixture release deadline expired"
            return ANSWERS[matches[0]]
        finally:
            with lock:
                held[0] -= 1

    with SwarmFixture(binary, reply) as fx:
        assert MODEL == f"{WIRE_MODEL}-{EFFORT}", MODEL
        admitted = fx.prefix
        admitted_path = fx.path
        assert admitted.endswith("/"), admitted
        assert admitted_path == admitted + "responses", (admitted, admitted_path)
        assert admitted != ALTERNATE, admitted
        fx.discovery = changing_discovery
        roster = fx.cwd / "route-roster.js"
        roster.write_text(ROSTER, encoding="utf-8")
        roster.chmod(0o600)

        with fx.popen("swarm", "--json", "--concurrency=3", roster.name) as proc:
            try:
                reached = wait_for_gate(all_waiting, proc, GATE_TIMEOUT)
                with lock:
                    held_before_release = held[0]
                release.set()
                try:
                    stdout, stderr = proc.communicate(timeout=PROCESS_TIMEOUT)
                except subprocess.TimeoutExpired as exc:
                    proc.kill()
                    stdout, stderr = proc.communicate(timeout=5)
                    raise AssertionError((
                        "swarm did not finish after release",
                        held_before_release, stdout[-400:], stderr[-400:],
                    )) from exc
            finally:
                release.set()
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=5)

        assert reached, (
            "three member POSTs were not live together", held_before_release,
            fx.gets, fx.posts, anomalies, stderr[-400:],
        )
        assert held_before_release == len(MEMBERS), (
            held_before_release, fx.posts, anomalies, stderr[-400:],
        )
        assert not anomalies, anomalies
        assert proc.returncode == 0, (
            proc.returncode, stdout[-800:], stderr[-800:],
        )
        assert stderr == b"", stderr[-400:]

        # One parent discovery GET; children never rediscover the mount.
        assert fx.gets == 1, ("rediscovery GET observed", fx.gets)
        with lock:
            served_before_control = list(served)
            replies_done = replies[0]
            hits = dict(prompt_hits)
        assert [route_prefix(doc) for doc in served_before_control] == [admitted], (
            served_before_control,
        )

        # Exactly one admitted POST per member, no retry and no other route.
        requests = fx.requests
        assert fx.posts == len(MEMBERS), ("POST attempts", fx.posts, len(requests))
        assert len(requests) == len(MEMBERS), requests
        assert replies_done == len(MEMBERS), replies_done
        assert hits == {name: 1 for name in MEMBERS}, hits
        assert fx.active == 0, fx.active

        headers = fx.headers
        assert len(headers) == len(requests), (len(headers), len(requests))
        seen = []
        for body, header in zip(requests, headers):
            assert header.get("authorization") == f"Bearer {fx.token}", header
            assert body.get("model") == WIRE_MODEL, body.get("model")
            reasoning = body.get("reasoning")
            assert isinstance(reasoning, dict), reasoning
            assert reasoning.get("effort") == EFFORT, reasoning
            assert body.get("stream") is True, body.get("stream")
            assert body.get("store") is False, body.get("store")
            wire = json.dumps(body, ensure_ascii=False)
            assert fx.token not in wire, "fixture bearer leaked into request body"
            matches = [name for name in MEMBERS if PROMPTS[name] in wire]
            assert len(matches) == 1, ("member prompts mixed in one request", matches)
            seen.extend(matches)
        assert sorted(seen) == sorted(MEMBERS), seen

        traffic = fx.traffic
        discovery_gets = [entry for entry in traffic if entry.get("method") == "GET"]
        assert len(discovery_gets) == 1, [
            entry.get("path") for entry in discovery_gets
        ]
        assert discovery_gets[0].get("headers", {}).get("authorization") == (
            f"Bearer {fx.token}"
        ), discovery_gets[0].get("headers")
        posts = [entry for entry in traffic if entry.get("method") == "POST"]
        assert [entry.get("path") for entry in posts] == [admitted_path] * len(MEMBERS), (
            [entry.get("path") for entry in posts],
        )
        for entry in traffic:
            path = entry.get("path", "")
            method = entry.get("method")
            if method == "POST":
                assert path == admitted_path, ("POST leaked to another route", path)
            else:
                assert method == "GET" and path == DISCOVERY_PATH, (
                    "unexpected route", method, path,
                )
                assert entry.get("body") is None, entry
            if path != admitted_path:
                text = json.dumps({
                    "path": path,
                    "headers": entry.get("headers", {}),
                    "body": entry.get("body"),
                }, ensure_ascii=False)
                for prompt in PROMPTS.values():
                    assert prompt not in text, ("prompt leaked to another route", path)
        for entry in posts:
            assert isinstance(entry.get("body"), dict), entry

        # Complete JSONL receipts: one per member, no error or credential leak.
        assert stdout.endswith(b"\n"), stdout[-400:]
        assert b"\x1b" not in stdout and b"\x1b" not in stderr, "ANSI in receipts"
        lines = stdout.splitlines()
        assert len(lines) == len(MEMBERS), lines
        rows = [json.loads(line) for line in lines]
        by_id = {}
        for row in rows:
            assert isinstance(row, dict), row
            assert set(row) <= RECEIPT_KEYS, row
            assert row.get("id") not in by_id, rows
            by_id[row.get("id")] = row
        assert set(by_id) == {"w01", "w02", "w03"}, sorted(by_id)
        for position, name in enumerate(MEMBERS, 1):
            row = by_id[f"w{position:02d}"]
            assert row.get("agent") == "developer", row
            assert row.get("provider") == "chatgpt", row
            assert row.get("model") == MODEL, row
            assert row.get("output") == ANSWERS[name], row
            assert not row.get("error"), row
        for label, data in (("stdout", stdout), ("stderr", stderr)):
            assert fx.token.encode() not in data, ("credential in " + label)
            lowered = data.decode("utf-8", "replace").lower()
            assert "authorization" not in lowered, ("authorization in " + label)
            assert "bearer" not in lowered, ("bearer in " + label)
            assert str(fx.config).encode() not in data, ("config path in " + label)
        for row in rows:
            assert fx.token not in json.dumps(row, ensure_ascii=False), (
                "credential in receipt", row,
            )

        # Control: the same discovery endpoint changes on a second GET. The
        # CLI run above must not have triggered it.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        probe = urllib.request.Request(
            fx.url + DISCOVERY_PATH,
            headers={
                "Authorization": f"Bearer {fx.token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        with opener.open(probe, timeout=5) as response:
            assert response.status == 200, response.status
            second = json.loads(response.read().decode("utf-8"))
        assert route_prefix(second) == ALTERNATE, second
        assert fx.gets == 2, fx.gets
        assert fx.posts == len(MEMBERS), fx.posts


def reject_changed_root(binary):
    def unexpected(_body, _index):
        raise AssertionError('worker sent a request despite the changed proxy root')

    with SwarmFixture(binary, unexpected) as alternate, SwarmFixture(binary, unexpected) as fx:
        discovery = fx.discovery

        def switch_config(index):
            assert index == 0
            replacement = fx.config.with_suffix('.next')
            replacement.write_text(fx.config.read_text().replace(fx.url, alternate.url), encoding='utf-8')
            replacement.replace(fx.config)
            return discovery

        fx.discovery = switch_config
        result = fx.run('swarm', '--json', '--count=2', 'Fixture root pin')
        assert result.returncode == 1, (result.stdout, result.stderr)
        rows = list(map(json.loads, result.stdout.splitlines()))
        assert {row['id'] for row in rows} == {'w01', 'w02'} and len(rows) == 2, rows
        assert all(row['error'] == 'delegated proxy root changed' and 'output' not in row for row in rows), rows
        assert (fx.gets, fx.posts, alternate.gets, alternate.posts) == (1, 0, 0, 0)


def main():
    binary = sys.argv[1] if len(sys.argv) > 1 else "./term-llm"
    run_swarm(binary)
    reject_changed_root(binary)
    print(
        "OK: swarm pinned one discovered mount with the fixture bearer and "
        "medium effort, without rediscovery, retry, prompt leakage or credential receipts; "
        "changed proxy root rejected before POST"
    )


if __name__ == "__main__":
    main()
