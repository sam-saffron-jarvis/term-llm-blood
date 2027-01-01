#!/usr/bin/env python3
"""Unresolved job names must never send a mutation request."""

import sys
from urllib.parse import urlsplit

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    f.jobs = [
        {"id": job_id, "name": name, "created_at": "2026-01-02T03:04:05Z"}
        for job_id, name in (
            ("job_1", "duplicate"),
            ("job_2", "duplicate"),
            ("job_3", "unrelated"),
        )
    ]
    for name in ("duplicate", "missing"):
        for action, flags in (
            ("update", ("--data", '{"name":"renamed"}')),
            ("delete", ("--cancel-active",)),
            ("trigger", ()),
            ("pause", ()),
            ("resume", ()),
        ):
            start = len(f.requests)
            result = f.run(action, name, *flags)
            requests = f.requests[start:]
            case = (action, name)
            assert all(req["method"] == "GET" for req in requests), (case, requests)
            assert any(urlsplit(req["path"]).path == "/ui/v2/jobs" for req in requests), (
                case, requests, result.stderr
            )
            assert result.returncode != 0, (case, result.stdout)
