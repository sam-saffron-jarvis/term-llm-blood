import json
import sys

from jobs_fixture import Jobs


def check_empty(fixture, args, message):
    result = fixture.run(*args, "--json")
    assert result.returncode == 0, (args, result)
    assert json.loads(result.stdout) == [], (args, result.stdout)

    result = fixture.run(*args)
    assert result.returncode == 0, (args, result)
    assert result.stdout.strip() == message, (args, result.stdout)


with Jobs(sys.argv[1]) as fixture:
    fixture.jobs = []
    fixture.runs = []
    fixture.events = []

    check_empty(fixture, ("list",), "No jobs found.")
    check_empty(fixture, ("active",), "No active runs found.")
    check_empty(fixture, ("runs",), "No runs found.")
    check_empty(fixture, ("run", "events", "run_1"), "No events found.")

    fixture.jobs = [{"id": "job_1", "name": "sample", "created_at": "2026-01-02T03:04:05Z"}]
    check_empty(fixture, ("active",), "No active runs found.")
