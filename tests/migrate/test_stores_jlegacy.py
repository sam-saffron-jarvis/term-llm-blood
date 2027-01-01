import sqlite3
import sys
from contextlib import closing

from scheduler_fixture import Scheduler, job


with Scheduler(sys.argv[1]) as s:
    created = s.create(job('legacy-job', args=['LEGACY_OUTPUT']))
    job_id = created['id']
    run_id = s.trigger(job_id)['id']
    finished = s.wait(run_id)
    assert finished['status'] == 'succeeded', finished
    job_path = f'/v2/jobs/{job_id}'
    saved_job = s.get(job_path)

    s.stop()
    path = s.root / 'data/term-llm-blood/jobs.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as db:
        with db:
            db.execute('DROP TABLE jobs_v2_schema_version')
            db.execute('DROP INDEX idx_job_runs_v2_summary_by_id')

    s.start()
    restored_job = s.get(job_path)
    assert restored_job == saved_job, restored_job
    listing = s.get(f'/v2/runs?job_id={job_id}&summary=true')
    assert listing['total'] == 1, listing
    summary, = listing['data']
    assert (summary['id'], summary['job_id'], summary['status']) == (
        run_id, job_id, 'succeeded',
    ), summary
    detail = s.get(f'/v2/runs/{run_id}')
    assert detail == finished, detail
    assert detail['stdout'] == 'LEGACY_OUTPUT', detail

    s.stop()
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        marker = db.execute('SELECT id, version FROM jobs_v2_schema_version').fetchall()
        assert marker == [(1, 2)], marker
        indexes = db.execute('PRAGMA index_list(job_runs_v2)').fetchall()
        assert any(row[1] == 'idx_job_runs_v2_summary_by_id' for row in indexes), indexes
