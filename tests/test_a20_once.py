"""A future UTC once job runs autonomously and is not scheduled again."""
import sys
import time
from datetime import datetime, timedelta, timezone

from scheduler_fixture import Scheduler, job


with Scheduler(sys.argv[1]) as s:
    marker = s.root / "once-fired"
    due = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=3)
    payload = job(name="once", command="/usr/bin/mkdir", args=[str(marker)])
    payload.update(
        enabled=True,
        trigger_type="once",
        trigger_config={"run_at": due.strftime("%Y-%m-%dT%H:%M:%SZ")},
    )
    deadline = time.monotonic() + 6
    created = s.create(payload)
    assert created["enabled"] is True, created
    job_id = created["id"]
    runs_path = f"/v2/runs?job_id={job_id}"

    # No HTTP requests after create until the child has executed: a scheduler
    # that only checks due jobs while handling requests must fail this test.
    while not marker.is_dir() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.is_dir() and time.monotonic() < deadline, "once job did not fire within 6s"
    assert marker.stat().st_mtime >= due.timestamp(), "once job fired before its UTC schedule"

    runs = s.get(runs_path)["data"]
    assert len(runs) == 1 and runs[0]["job_id"] == job_id, runs
    run_id = runs[0]["id"]
    run = s.wait(run_id)
    assert run["status"] == "succeeded", run
    saved = s.get(f"/v2/jobs/{job_id}")
    assert saved["enabled"] is False, saved

    # Leave the server idle across more ticks after completion before checking
    # the full run list, including any queued or failed duplicate attempts.
    time.sleep(2)
    runs = s.get(runs_path)["data"]
    assert [run["id"] for run in runs] == [run_id], runs
