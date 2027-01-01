import sys
import time
from urllib.parse import urlencode

from scheduler_fixture import Scheduler, job


def main():
    with Scheduler(sys.argv[1]) as s:
        payload = job(name="busy", command="/usr/bin/sleep", args=["3"])
        payload["concurrency_policy"] = "forbid"
        job_id = s.create(payload)["id"]
        run_id = s.trigger(job_id)["id"]

        deadline = time.monotonic() + 5
        while True:
            run = s.get(f"/v2/runs/{run_id}")
            if run["status"] == "running":
                break
            assert run["status"] in {"queued", "claimed"}, run
            assert time.monotonic() < deadline, run
            time.sleep(0.02)

        status, response = s.api("POST", f"/v2/jobs/{job_id}/trigger")
        assert 400 <= status < 500, (status, response)
        run = s.wait(run_id)
        assert run["status"] == "succeeded", run

        runs = s.get("/v2/runs?" + urlencode({"job_id": job_id}))
        assert runs["total"] == 1, runs
        assert [item["id"] for item in runs["data"]] == [run_id], runs


if __name__ == "__main__":
    main()
