#!/usr/bin/env python3
"""A19 creates a job from inline nested JSON without coercing values."""

import json
import sys

from jobs_fixture import Jobs


def main(binary):
    payload = {
        "name": "inline-create",
        "enabled": False,
        "runner_config": {
            "prompt": "Line one\nLine two",
            "options": [True, False, 1, 1.0, None, "1", {"empty": []}],
        },
    }
    with Jobs(binary) as f:
        f.reply = {"id": "job_created", "name": "inline-create", "enabled": False}
        result = f.run("create", "--data", json.dumps(payload), "--json")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert [(r["method"], r["path"]) for r in f.requests] == [
            ("POST", "/ui/v2/jobs"),
        ], f.requests
        body = f.requests[0]["body"]
        # Python equality alone treats booleans, integers and equal floats alike.
        assert json.dumps(body, sort_keys=True) == json.dumps(payload, sort_keys=True), body
        assert json.loads(result.stdout) == f.reply, result.stdout


if __name__ == "__main__":
    main(sys.argv[1])
