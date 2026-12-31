import sys
from time import monotonic, sleep
from urllib.parse import urlencode

from scheduler_fixture import Scheduler, job


def check_failure(run, run_id):
    assert run["id"] == run_id, run
    assert run["status"] == "failed", run
    assert run["exit_code"] == 1, run
    assert run["attempt"] == 1, run


with Scheduler(sys.argv[1]) as s:
    job_id = s.create(job(name="nonzero", command="/usr/bin/false", args=[]))["id"]
    run_id = s.trigger(job_id)["id"]
    check_failure(s.wait(run_id), run_id)
    check_failure(s.get(f"/v2/runs/{run_id}"), run_id)

    runs_path = "/v2/runs?" + urlencode({"job_id": job_id})
    deadline = monotonic() + 1
    while True:
        runs = s.get(runs_path)
        assert runs["total"] == 1, runs
        assert len(runs["data"]) == 1, runs
        check_failure(runs["data"][0], run_id)
        if monotonic() >= deadline:
            break
        sleep(0.1)
