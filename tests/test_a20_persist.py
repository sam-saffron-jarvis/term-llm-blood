import sys
import time

from scheduler_fixture import Scheduler, job


def main():
    with Scheduler(sys.argv[1]) as s:
        marker = s.root / 'executions.txt'
        program = (
            'import sys\n'
            'with open(sys.argv[1], "a", encoding="utf-8") as f:\n'
            '    f.write("ran\\n")\n'
            'print("persisted output")\n'
        )
        payload = job('restart persistence', sys.executable,
                      ['-I', '-S', '-c', program, str(marker)])
        created = s.create(payload)
        job_id = created['id']
        run_id = s.trigger(job_id)['id']
        completed = s.wait(run_id)
        assert completed['status'] == 'succeeded', completed
        assert completed['stdout'] == 'persisted output\n', completed
        assert marker.read_text() == 'ran\n'

        s.stop()
        s.start()

        saved = s.get(f'/v2/jobs/{job_id}')
        assert saved['id'] == job_id and saved['name'] == payload['name'], saved
        assert [item['id'] for item in s.get('/v2/jobs')['data']] == [job_id]
        assert s.get(f'/v2/runs/{run_id}') == completed

        # Give the restarted worker time to pick up any mistakenly requeued work.
        deadline = time.monotonic() + 1
        while True:
            runs = s.get(f'/v2/runs?job_id={job_id}')
            assert runs['total'] == 1, runs
            assert [item['id'] for item in runs['data']] == [run_id], runs
            assert runs['data'][0]['status'] == 'succeeded', runs
            count = marker.read_text()
            assert count == 'ran\n', count
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)


if __name__ == '__main__':
    main()
