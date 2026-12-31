import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    f.jobs = [{'id': 'job_1', 'name': 'sample', 'created_at': '2026-01-02T03:04:05Z'}]
    payload = f.root / 'job.json'
    payload.write_text('{"name":"sample"}\n', encoding='utf-8')
    data = '{"name":"sample"}'

    cases = [
        ('list', 'extra'),
        ('active', 'extra'),
        ('create', 'extra', '--data', data),
        ('runs', 'sample', 'extra'),
        ('not-a-command',),
        ('run', 'not-a-command', 'run_1'),
        ('--no-such-flag',),
        ('--no-such-flag', 'list'),
        ('get', 'sample', '--no-such-flag=value'),
        ('run', 'get', 'run_1', '--no-such-flag'),
        ('update', 'sample', 'extra', '--data', data),
        ('update', '--data', data),
        ('create', '--file', str(payload), '--data', data),
        ('update', 'sample', f'--data={data}', f'--file={payload}'),
    ]
    for action in ('get', 'delete', 'trigger', 'pause', 'resume'):
        cases.extend([(action,), (action, 'sample', 'extra')])
    for action in ('get', 'events', 'cancel'):
        cases.extend([('run', action), ('run', action, 'run_1', 'extra')])

    for args in cases:
        result = f.run(*args)
        assert not f.requests, (args, f.requests)
        assert result.returncode != 0, (args, result.stdout, result.stderr)
