import json
import sys
from urllib.parse import parse_qs, urlsplit

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    f.jobs = [{'id': 'job_1', 'name': 'sample', 'created_at': '2026-01-02T03:04:05Z'}]
    # Ten runs fill the first page; the claimed run is only on the second.
    statuses = ['running', 'queued'] + ['succeeded', 'failed'] * 4
    statuses += ['claimed', 'cancelled']
    f.runs = [
        {
            'id': f'run_{i}',
            'job_id': 'job_1',
            'scheduled_for': f'2026-01-02T03:04:{59 - i:02d}Z',
            'status': status,
        }
        for i, status in enumerate(statuses)
    ]

    result = f.run('active', '--json')
    assert result.returncode == 0, result.stderr
    active = json.loads(result.stdout)
    assert isinstance(active, list) and len(active) == 3, active
    assert {r['run_id']: r['status'] for r in active} == {
        'run_0': 'running', 'run_1': 'queued', 'run_10': 'claimed',
    }, active

    pages = [
        (req['method'], parse_qs(url.query))
        for req in f.requests
        if (url := urlsplit(req['path'])).path == '/ui/v2/runs'
    ]
    assert len(pages) >= 2, f.requests
    for (method, query), offset in zip(pages[:2], ('0', '10')):
        assert method == 'GET', pages
        assert query['job_id'] == ['job_1'], pages
        assert query['summary'] == ['true'], pages
        assert query['limit'] == ['10'], pages
        assert query['offset'] == [offset], pages
