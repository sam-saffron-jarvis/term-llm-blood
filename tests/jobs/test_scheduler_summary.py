import sys

from scheduler_fixture import Scheduler, job


with Scheduler(sys.argv[1]) as s:
    created = s.create(job('summary', command=sys.executable, args=[
        '-c', "import sys; sys.stdout.write('summary-out'); sys.stderr.write('summary-err')",
    ]))
    job_id = created['id']
    run_id = s.trigger(job_id)['id']
    finished = s.wait(run_id)
    assert finished['status'] == 'succeeded', finished

    listing = s.get(f'/v2/runs?job_id={job_id}&summary=true')
    assert listing['total'] == 1, listing
    summary, = listing['data']
    assert summary['id'] == run_id and summary['status'] == 'succeeded', summary
    assert not {'stdout', 'stderr', 'response'}.intersection(summary), summary

    detail = s.get(f'/v2/runs/{run_id}')
    assert detail['id'] == run_id, detail
    assert detail['stdout'] == 'summary-out', detail
    assert detail['stderr'] == 'summary-err', detail
