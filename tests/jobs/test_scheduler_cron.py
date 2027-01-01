from datetime import datetime, timedelta, timezone
import sys

from scheduler_fixture import Scheduler, job


def main():
    # Sydney is UTC+11 in January and UTC+10 in July. Use a date well
    # away from DST changes and a due time that cannot race the manual run.
    cutoff = datetime.now(timezone.utc) + timedelta(hours=1)
    due = min(
        candidate
        for year in (cutoff.year, cutoff.year + 1)
        for month, utc_hour in ((1, 1), (7, 2))
        if (candidate := datetime(year, month, 15, utc_hour, 17, tzinfo=timezone.utc))
        > cutoff
    )
    expression = f"17 12 15 {due.month} *"
    payload = job(name="sydney-cron")
    payload.update(
        enabled=True,
        trigger_type="cron",
        trigger_config={"expression": expression, "timezone": "UTC"},
        schedule_timezone="Australia/Sydney",
    )

    with Scheduler(sys.argv[1]) as s:
        invalid = {**payload, "trigger_config": {"expression": f"0 {expression}"}}
        status, body = s.api("POST", "/v2/jobs", invalid)
        assert status == 400, (status, body)

        created = s.create(payload)
        assert created["schedule_timezone"] == "Australia/Sydney", created
        next_run = created["next_run_at"]
        assert datetime.fromisoformat(next_run.replace("Z", "+00:00")) == due, created

        run = s.trigger(created["id"])
        assert run["trigger"] == "manual", run
        terminal = s.wait(run["id"])
        assert terminal["status"] == "succeeded", terminal
        current = s.get(f"/v2/jobs/{created['id']}")
        assert current["next_run_at"] == next_run, current


if __name__ == "__main__":
    main()
