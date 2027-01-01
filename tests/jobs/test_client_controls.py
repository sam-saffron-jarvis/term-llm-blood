import json
import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    job_id = "job_42"
    cases = (
        ("pause", {"id": job_id, "name": "sample", "enabled": False}),
        ("resume", {"id": job_id, "name": "sample", "enabled": True}),
        ("trigger", {"id": "run_17", "job_id": job_id, "status": "queued"}),
    )
    for action, reply in cases:
        f.reply = reply
        start = len(f.requests)
        result = f.run(action, job_id)
        assert result.returncode == 0, (action, result.stdout, result.stderr)
        requests = [
            (req["method"], req["path"], req["body"])
            for req in f.requests[start:]
        ]
        assert requests == [("POST", f"/ui/v2/jobs/{job_id}/{action}", None)], requests

        payload = json.loads(result.stdout)
        assert isinstance(payload, dict), (action, payload)
        for key, value in reply.items():
            assert key in payload and payload[key] == value, (action, payload)
