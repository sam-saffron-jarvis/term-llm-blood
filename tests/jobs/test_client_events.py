import sys
from urllib.parse import parse_qs, urlsplit

from jobs_fixture import Jobs


def main():
    run_id = "run_123"
    message = "Collected the scheduled report"
    with Jobs(sys.argv[1]) as f:
        f.events = [{
            "id": 1,
            "run_id": run_id,
            "event_type": "completed",
            "message": message,
            "created_at": "2026-01-02T03:04:05Z",
        }] * 4
        for flags, limit, offset in (
            ((), "200", "0"),
            (("--limit=17", "--offset", "3"), "17", "3"),
        ):
            before = len(f.requests)
            result = f.run("run", "events", run_id, *flags)
            assert result.returncode == 0, result.stderr
            assert message in result.stdout, result.stdout

            requests = f.requests[before:]
            assert len(requests) == 1, requests
            request = requests[0]
            assert request["method"] == "GET", request
            url = urlsplit(request["path"])
            assert url.path == f"/ui/v2/runs/{run_id}/events", request
            assert parse_qs(url.query) == {"limit": [limit], "offset": [offset]}, request


if __name__ == "__main__":
    main()
