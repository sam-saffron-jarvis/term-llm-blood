import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as default, Jobs(sys.argv[1]) as explicit:
    result = default.run('list', '--json')
    assert result.returncode == 0, (result.stdout, result.stderr)
    request, = default.requests
    assert request['method'] == 'GET', request
    assert request['path'] == '/ui/v2/jobs?limit=500', request
    assert request['headers'].get('authorization') == 'Bearer example-token', request

    result = default.run(
        'list', '--json', '--server', explicit.url + '/', '--token', 'explicit-token',
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(default.requests) == 1, default.requests
    request, = explicit.requests
    assert request['method'] == 'GET', request
    assert request['path'] == '/ui/v2/jobs?limit=500', request
    assert request['headers'].get('authorization') == 'Bearer explicit-token', request

    help_result = default.run('--help')
    assert help_result.returncode == 0, help_result
    assert '--token' in help_result.stdout, help_result.stdout
    assert 'example-token' not in help_result.stdout, help_result.stdout

    result = default.run(
        'list', '--json', '--server', explicit.url + '/', '--token=',
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(explicit.requests) == 2, explicit.requests
    assert 'authorization' not in explicit.requests[1]['headers'], explicit.requests[1]
