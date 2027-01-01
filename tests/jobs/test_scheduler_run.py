#!/usr/bin/env python3
import json
import sys

from scheduler_fixture import Scheduler, job


with Scheduler(sys.argv[1]) as s:
    for payload, expected in (
        (
            job(name="manual-output", args=["%s\\n", "hello world", "$HOME; *"]),
            {
                "status": "succeeded",
                "exit_code": 0,
                "stdout": "hello world\n$HOME; *\n",
            },
        ),
        (
            job(name="manual-failure", command="/usr/bin/false", args=["unused"]),
            {"status": "failed", "exit_code": 1},
        ),
    ):
        created = s.create(payload)
        status, queued = s.api("POST", f"/v2/jobs/{created['id']}/trigger")
        assert status == 202, (status, queued)
        assert queued["job_id"] == created["id"], queued
        run_id = queued["id"]
        run = s.wait(run_id)
        expected.update(id=run_id, job_id=created["id"], trigger="manual")
        for key, value in expected.items():
            assert run[key] == value, (key, value, run)

        result = s.cli("run", "get", run_id)
        assert result.returncode == 0, result.stderr
        cli_run = json.loads(result.stdout)
        for key, value in expected.items():
            assert cli_run[key] == value, (key, value, cli_run)
