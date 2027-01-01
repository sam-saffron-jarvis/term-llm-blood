"""Verify a fresh Blood jobs database matches the pinned Go jobs v2 layout."""
import sqlite3
import sys
from contextlib import closing

from stores_fixture import Lab

COLUMNS = {
    'jobs_v2': ('id name enabled runner_type runner_config trigger_type trigger_config '
                'schedule_timezone concurrency_policy max_concurrent_runs retry_policy '
                'timeout_seconds misfire_policy labels next_run_at created_at updated_at'),
    'job_runs_v2': ('id job_id attempt trigger scheduled_for status worker_id session_id '
                    'started_at finished_at exit_code error stdout stderr thinking response '
                    'exit_reason truncated turn_count input_tokens output_tokens created_at updated_at'),
    'job_run_events_v2': 'id run_id event_type message data created_at',
    'jobs_v2_schema_version': 'id version',
}
SUMMARY = ('attempt trigger scheduled_for status worker_id session_id started_at finished_at '
           'exit_code error exit_reason truncated turn_count input_tokens output_tokens')
INDEXES = {
    'idx_jobs_v2_next_run_at': ('jobs_v2', 0, 'next_run_at'),
    'idx_job_runs_v2_status': ('job_runs_v2', 0, 'status scheduled_for'),
    'idx_job_run_events_v2_run_id_id': ('job_run_events_v2', 0, 'run_id id'),
    'idx_job_runs_v2_summary_by_job_created': ('job_runs_v2', 0, f'job_id -created_at id {SUMMARY} updated_at'),
    'idx_job_runs_v2_summary_created': ('job_runs_v2', 0, f'-created_at id job_id {SUMMARY} updated_at'),
    'idx_job_runs_v2_summary_by_id': ('job_runs_v2', 1, f'id job_id {SUMMARY} created_at updated_at'),
}


def main():
    with Lab(sys.argv[1]) as lab:
        lab.init('jobs')
        check = lab.check('jobs')
        assert check.returncode == 0, check.stderr
        with closing(sqlite3.connect(lab.path)) as db:
            assert set(db.execute("SELECT name FROM sqlite_schema WHERE type='table'")) == {
                (table,) for table in (*COLUMNS, 'sqlite_sequence')}
            for table, columns in COLUMNS.items():
                assert [r[1] for r in db.execute(f'PRAGMA table_xinfo({table})')] == columns.split(), table
            assert db.execute('SELECT * FROM jobs_v2_schema_version').fetchall() == [(1, 2)]
            for index, (table, unique, keys) in INDEXES.items():
                assert any(r[1:5] == (index, unique, 'c', 0)
                           for r in db.execute(f'PRAGMA index_list({table})')), index
                actual = [('-' if r[3] else '') + r[2]
                          for r in db.execute(f'PRAGMA index_xinfo({index})') if r[5]]
                assert actual == keys.split(), (index, actual)
            db.execute('PRAGMA foreign_keys=ON')
            db.execute("INSERT INTO jobs_v2(id,name,runner_type,runner_config,trigger_type,trigger_config) "
                       "VALUES ('j','fixture','exec','{}','manual','{}')")
            db.execute("INSERT INTO job_runs_v2(id,job_id,attempt,trigger,scheduled_for,status) "
                       "VALUES ('r','j',1,'manual','2026-12-29T00:00:00Z','queued')")
            db.execute("INSERT INTO job_run_events_v2(run_id,event_type) VALUES ('r','queued')")
            db.execute("DELETE FROM jobs_v2 WHERE id='j'")
            for table in ('job_runs_v2', 'job_run_events_v2'):
                assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (0,), table


if __name__ == '__main__':
    main()
