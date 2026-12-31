#!/usr/bin/env python3
import json
import sys
from urllib.parse import urlsplit

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    created_at = '2026-01-02T03:04:05Z'
    f.jobs = [
        {'id': 'job_1', 'name': 'sample-extra', 'created_at': created_at},
        {'id': 'job_2', 'name': 'sample', 'created_at': created_at},
    ]
    payload = {'enabled': False, 'timeout_seconds': 45, 'labels': {'team': 'ops'}}
    f.reply = {
        'id': 'job_2',
        'name': 'sample',
        'enabled': False,
        'timeout_seconds': 45,
        'labels': {'team': 'ops'},
        'created_at': created_at,
    }

    result = f.run('update', 'sample', stdin=json.dumps(payload, indent=2) + '\n')

    assert result.returncode == 0, result.stderr
    assert len(f.requests) == 2, f.requests
    lookup, patch = f.requests
    assert lookup['method'] == 'GET' and urlsplit(lookup['path']).path == '/ui/v2/jobs', lookup
    assert (patch['method'], patch['path'], patch['body']) == (
        'PATCH', '/ui/v2/jobs/job_2', payload,
    ), patch
    output = json.loads(result.stdout)
    assert {key: output[key] for key in f.reply} == f.reply, output
