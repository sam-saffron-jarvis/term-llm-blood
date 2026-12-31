#!/usr/bin/env python3
import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    token = "example-token"
    remote_error = "remote-only diagnostic for the create failure"
    f.status = 500
    f.reply = {"error": {"message": f"{remote_error}: {token}"}}

    result = f.run("create", "--data", '{"name":"demo"}')

    requests = [(req["method"], req["path"]) for req in f.requests]
    assert requests == [("POST", "/ui/v2/jobs")], requests
    assert result.returncode != 0, "create succeeded despite HTTP 500"
    assert token not in result.stderr, "stderr exposed the jobs token"
    assert remote_error not in result.stderr, "stderr exposed the raw remote error"
