#!/usr/bin/env python3
import json
import sys
from urllib.parse import parse_qs, urlsplit

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    f.jobs = [
        {"id": "job_1", "name": "middle", "created_at": "2026-01-02T03:04:05Z"},
        {"id": "job_2", "name": "oldest", "created_at": "2026-01-01T03:04:05Z"},
        {"id": "job_3", "name": "newest", "created_at": "2026-01-03T03:04:05Z"},
    ]
    result = f.run("--json")
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)
    assert isinstance(rows, list), rows
    assert [row["id"] for row in rows] == ["job_3", "job_1", "job_2"], rows

    assert len(f.requests) == 1, f.requests
    request = f.requests[0]
    target = urlsplit(request["path"])
    assert request["method"] == "GET", request
    assert target.path == "/ui/v2/jobs", target
    assert parse_qs(target.query, keep_blank_values=True) == {"limit": ["500"]}, target
