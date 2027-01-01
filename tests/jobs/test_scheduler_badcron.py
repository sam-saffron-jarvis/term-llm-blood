import sys

from scheduler_fixture import Scheduler, job


def check_schedule_validation(s):
    cases = (
        ('too-few-fields', 'cron', {'expression': '* * * *', 'timezone': 'UTC'}),
        ('too-many-fields', 'cron', {'expression': '* * * * * *', 'timezone': 'UTC'}),
        ('out-of-bounds-range', 'cron', {'expression': '0-60 * * * *', 'timezone': 'UTC'}),
        ('reversed-range', 'cron', {'expression': '20-10 * * * *', 'timezone': 'UTC'}),
        ('bad-timezone', 'cron', {'expression': '0 0 * * *', 'timezone': 'Etc/Not_A_Zone'}),
        # Searches a whole year of a named zone, within the scheduler's reply deadline.
        ('no-such-day', 'cron', {'expression': '0 0 30 2 *', 'timezone': 'Australia/Sydney'}),
        ('impossible-date', 'once', {'run_at': '2099-02-30T00:00:00Z'}),
    )
    for name, kind, config in cases:
        payload = job(name)
        payload.update(trigger_type=kind, trigger_config=config)
        status, response = s.api('POST', '/v2/jobs', payload)
        assert 400 <= status < 500, f'{name}: expected 4xx, got {status}: {response!r}'

    # Check that valid schedules with the same request shape are accepted.
    for kind, config in (
        ('cron', {'expression': '0 0 * * *', 'timezone': 'UTC'}),
        ('once', {'run_at': '2099-02-28T00:00:00Z'}),
    ):
        payload = job(f'valid-{kind}')
        payload.update(trigger_type=kind, trigger_config=config)
        s.create(payload)


if __name__ == '__main__':
    with Scheduler(sys.argv[1]) as scheduler:
        check_schedule_validation(scheduler)
