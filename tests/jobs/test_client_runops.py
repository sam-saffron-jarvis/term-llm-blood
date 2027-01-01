#!/usr/bin/env python3
import json
import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    run_id = "run_42-a"
    path = f"/ui/v2/runs/{run_id}"
    timestamp = "2026-01-02T03:04:05Z"
    details = {
        "id": run_id,
        "job_id": "job_1",
        "attempt": 1,
        "trigger": "manual",
        "scheduled_for": timestamp,
        "created_at": timestamp,
        "updated_at": timestamp,
        "status": "running",
        "stdout": "first line\nsecond line\n",
        "stderr": "warning\n",
    }
    cancelled = dict(details, status="cancelled", finished_at=timestamp)
    for action, method, expected_path, reply in (
        ("get", "GET", path, details),
        ("cancel", "POST", f"{path}/cancel", cancelled),
    ):
        f.reply = reply
        before = len(f.requests)
        result = f.run("run", action, run_id)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == reply, result.stdout
        (request,) = f.requests[before:]
        assert request["method"] == method, request
        assert request["path"] == expected_path, request
        assert request["body"] is None, request
