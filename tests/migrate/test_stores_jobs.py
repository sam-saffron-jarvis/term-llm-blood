"""Exercise scheduler persistence through the canonical Go jobs tables."""
from contextlib import closing
import json
import sqlite3
import sys

from scheduler_fixture import Scheduler, job


with Scheduler(sys.argv[1]) as s:
    payload = job(name="a22-persistence", args=["A22_PERSISTED"])
    job_id = s.create(payload)["id"]
    run_id = s.trigger(job_id)["id"]
    run_path = f"/v2/runs/{run_id}"
    run = s.wait(run_id)
    assert (run["job_id"], run["status"], run["exit_code"], run["stdout"]) == (
        job_id, "succeeded", 0, "A22_PERSISTED"
    ), run
    events = s.get(f"{run_path}/events")["data"]
    assert [e["event_type"] for e in events] == ["queued", "running", "succeeded"], events

    s.stop()
    path = s.root / "data/term-llm-blood/jobs.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT id, version FROM jobs_v2_schema_version").fetchall() == [(1, 2)]
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert {name for name, in tables if not name.startswith("sqlite_")} == {
            "jobs_v2", "job_runs_v2", "job_run_events_v2", "jobs_v2_schema_version"
        }, tables
        saved_job = db.execute(
            "SELECT name, enabled, runner_type, runner_config, trigger_type, "
            "trigger_config, next_run_at, created_at, updated_at FROM jobs_v2 WHERE id=?", (job_id,)
        ).fetchone()
        assert saved_job and saved_job[:3] == (payload["name"], 1, "program"), saved_job
        assert json.loads(saved_job[3]) == payload["runner_config"], saved_job
        assert saved_job[4] == "manual" and json.loads(saved_job[5]) == {}, saved_job
        assert saved_job[6] is None and all(saved_job[7:]), saved_job
        saved_run = db.execute(
            "SELECT job_id, attempt, trigger, status, exit_code, stdout, "
            "scheduled_for, started_at, finished_at, created_at, updated_at "
            "FROM job_runs_v2 WHERE id=?", (run_id,)
        ).fetchone()
        assert saved_run and saved_run[:6] == (job_id, 1, "manual", "succeeded", 0, "A22_PERSISTED"), saved_run
        assert all(saved_run[6:]), saved_run
        saved_events = db.execute(
            "SELECT id, run_id, event_type, message, created_at FROM job_run_events_v2 "
            "WHERE run_id=? ORDER BY id", (run_id,)
        ).fetchall()
        assert [row[:4] for row in saved_events] == [
            tuple(e[key] for key in ("id", "run_id", "event_type", "message")) for e in events
        ], saved_events
        assert all(row[4] for row in saved_events), saved_events
        assert not db.execute("PRAGMA foreign_key_check").fetchall()

    s.start()
    assert s.get(run_path) == run
    assert s.get(f"{run_path}/events")["data"] == events
