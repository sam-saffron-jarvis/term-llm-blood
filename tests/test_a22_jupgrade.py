#!/usr/bin/env python3
"""Scheduler startup upgrades a v1 Go jobs database without rewriting history."""
import sqlite3
import sys
from contextlib import closing

from scheduler_fixture import Scheduler, job

INDEX = "idx_job_runs_v2_summary_by_id"
SUMMARY_COLUMNS = (
    "id job_id attempt trigger scheduled_for status worker_id session_id started_at "
    "finished_at exit_code error exit_reason truncated turn_count input_tokens "
    "output_tokens created_at updated_at"
).split()


def marker(db):
    return db.execute("SELECT id, version FROM jobs_v2_schema_version").fetchall()


def index_columns(db):
    return [row[2] for row in db.execute(f"PRAGMA index_info({INDEX})")]


def history(db):
    return (
        db.execute("SELECT * FROM job_runs_v2 ORDER BY id").fetchall(),
        db.execute("SELECT * FROM job_run_events_v2 ORDER BY id").fetchall(),
    )


with Scheduler(sys.argv[1]) as s:
    created = s.create(job(name="schema-upgrade"))
    run_id = s.trigger(created["id"])["id"]
    run = s.wait(run_id)
    assert run["status"] == "succeeded" and run["stdout"] == "HELLO", run
    s.stop()

    uri = (s.root / "data/term-llm-blood/jobs.sqlite3").as_uri()
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        assert marker(db) == [(1, 2)]
        assert index_columns(db) == SUMMARY_COLUMNS
        before = history(db)
        assert len(before[0]) == 1 and before[0][0][0] == run_id, before[0]
        assert before[1] and all(row[1] == run_id for row in before[1]), before[1]
        db.execute("UPDATE jobs_v2_schema_version SET version = 1 WHERE id = 1")
        db.execute(f"DROP INDEX {INDEX}")
        assert marker(db) == [(1, 1)] and not index_columns(db)

    s.start()
    assert s.get(f"/v2/runs/{run_id}") == run
    s.stop()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        assert marker(db) == [(1, 2)]
        assert index_columns(db) == SUMMARY_COLUMNS
        indexes = {row[1]: (row[2], row[4]) for row in db.execute("PRAGMA index_list(job_runs_v2)")}
        assert indexes[INDEX] == (1, 0), indexes
        assert history(db) == before
