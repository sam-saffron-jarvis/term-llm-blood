import sys

from scheduler_fixture import Scheduler, job


def main():
    with Scheduler(sys.argv[1]) as s:
        existing = s.create(job())
        for path in ("/v2/jobs/job_missing", "/v2/runs/run_missing"):
            status, body = s.api("GET", path)
            assert status == 404, (path, status, body)

        path = f"/v2/jobs/{existing['id']}"
        status, body = s.api("PUT", path, job(name="unexpected"))
        assert status == 405, (path, status, body)

        listing = s.get("/v2/jobs")
        assert listing["total"] == 1, listing
        assert [(item["id"], item["name"]) for item in listing["data"]] == [
            (existing["id"], existing["name"]),
        ], listing


if __name__ == "__main__":
    main()
