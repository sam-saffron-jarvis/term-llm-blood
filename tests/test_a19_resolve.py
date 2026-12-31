import json
import sys
from urllib.parse import urlsplit

from jobs_fixture import Jobs


if __name__ == "__main__":
    with Jobs(sys.argv[1]) as f:
        f.jobs = [
            {"id": "legacy-maintenance", "name": "Nightly maintenance"},
            {"id": "legacy-metrics", "name": "Nightly metrics"},
            {"id": "job_1", "name": "Sample"},
        ]
        for key in ("Nightly maintenance", "legacy-main", "job_1"):
            fast_path = key == "job_1"
            job = f.jobs[2] if fast_path else f.jobs[0]
            f.reply = job
            start = len(f.requests)
            result = f.run("get", key, "--json")
            assert result.returncode == 0, (key, result.stderr)
            assert json.loads(result.stdout)["id"] == job["id"], (key, result.stdout)

            actual = [
                (request["method"], urlsplit(request["path"]).path)
                for request in f.requests[start:]
            ]
            expected = [] if fast_path else [("GET", "/ui/v2/jobs")]
            expected.append(("GET", f"/ui/v2/jobs/{job['id']}"))
            assert actual == expected, (key, actual, expected)
