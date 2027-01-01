#!/usr/bin/env python3
import json
import sys

from jobs_fixture import Jobs


SECRETS = ("fixture-token-value-61a9", "fixture-password-value-70b8", "fixture-other-value-93c2")


def read_json(result):
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    decoded = json.dumps(payload)
    for secret in SECRETS:
        assert secret not in result.stdout and secret not in decoded, "runner env leaked to stdout"
        assert secret not in result.stderr, "runner environment value leaked to stderr"
    return payload


def assert_preserved(actual, expected):
    for key, value in expected.items():
        if key != "runner_config":
            assert actual[key] == value, key
    for key, value in expected["runner_config"].items():
        if key != "env":
            assert actual["runner_config"][key] == value, key


with Jobs(sys.argv[1]) as f:
    first = {
        "id": "job_1",
        "name": "sample",
        "enabled": True,
        "runner_type": "program",
        "trigger_type": "manual",
        "trigger_config": {},
        "created_at": "2026-01-02T03:04:05Z",
        "runner_config": {
            "command": "echo",
            "args": ["public argument"],
            "env": {"TOKEN": SECRETS[0], "PASSWORD": SECRETS[1]},
        },
    }
    second = {
        **first,
        "id": "job_2",
        "name": "another",
        "created_at": "2026-01-01T03:04:05Z",
        "runner_config": {"command": "printf", "env": {"MODE": SECRETS[2]}},
    }
    f.reply = first
    f.jobs = [first, second]

    assert_preserved(read_json(f.run("get", "job_1", "--json")), first)
    rows = read_json(f.run("list", "--json"))
    assert isinstance(rows, list) and len(rows) == 2
    by_id = {row["id"]: row for row in rows}
    for expected in f.jobs:
        assert_preserved(by_id[expected["id"]], expected)
