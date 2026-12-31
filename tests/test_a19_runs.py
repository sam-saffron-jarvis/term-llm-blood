import json
import sys
from urllib.parse import parse_qs, urlsplit

from jobs_fixture import Jobs


def run_row(run_id, job_id, hour):
    return {
        'id': run_id,
        'job_id': job_id,
        'status': 'succeeded',
        'trigger': 'manual',
        'scheduled_for': f'2026-01-02T{hour:02d}:00:00Z',
    }


with Jobs(sys.argv[1]) as f:
    f.jobs = [{'id': 'job_1', 'name': 'sample', 'created_at': '2026-01-02T03:04:05Z'}]
    f.runs = [
        run_row('run_other', 'job_2', 4),
        run_row('run_first', 'job_1', 3),
        run_row('run_second', 'job_1', 2),
        run_row('run_third', 'job_1', 1),
    ]

    result = f.run('runs', 'sample', '--json', '--limit', '1', '--offset=1')
    assert result.returncode == 0, result.stderr
    page = json.loads(result.stdout)
    assert [row['id'] for row in page] == ['run_second'], page
    assert [(r['method'], urlsplit(r['path']).path) for r in f.requests] == [
        ('GET', '/ui/v2/jobs'),
        ('GET', '/ui/v2/runs'),
    ], f.requests
    query = parse_qs(urlsplit(f.requests[-1]['path']).query)
    assert query == {'limit': ['1'], 'offset': ['1'], 'job_id': ['job_1']}, query

    f.requests.clear()
    result = f.run('runs', 'job_1')
    assert result.returncode == 0, result.stderr
    assert all(run in result.stdout for run in ('run_first', 'run_second', 'run_third')), result.stdout
    assert 'run_other' not in result.stdout, result.stdout
    assert len(f.requests) == 1, f.requests
    request = f.requests[0]
    path = urlsplit(request['path'])
    assert (request['method'], path.path) == ('GET', '/ui/v2/runs'), request
    query = parse_qs(path.query)
    assert query == {'limit': ['50'], 'offset': ['0'], 'job_id': ['job_1'], 'summary': ['true']}, query
