"""Exercise native scheduler event history through HTTP and the jobs CLI."""
import json
import sys

from scheduler_fixture import Scheduler, job


def check_run(scheduler, payload, terminal):
    definition = scheduler.create(payload)
    run_id = scheduler.trigger(definition["id"])["id"]
    run = scheduler.wait(run_id)
    assert run["status"] == terminal, run

    path = f"/v2/runs/{run_id}/events"
    history = scheduler.get(path)
    events = history["data"]
    kinds = [event["event_type"] for event in events]
    assert kinds[0] == "queued" and kinds[-1] == terminal, events
    assert "running" in kinds[1:-1], events
    assert all(event["run_id"] == run_id for event in events), events
    ids = [event["id"] for event in events]
    assert all(type(event_id) is int for event_id in ids), ids
    assert all(left < right for left, right in zip(ids, ids[1:])), ids
    return run_id, path, events


def main():
    with Scheduler(sys.argv[1]) as scheduler:
        run_id, path, events = check_run(scheduler, job("events-ok"), "succeeded")
        check_run(scheduler, job("events-fail", "/usr/bin/false", []), "failed")
        assert scheduler.get(path)["data"] == events

        first = scheduler.get(f"{path}?limit=1&offset=0")
        assert first["data"] == events[:1], first
        offset = len(events) - 1
        page = scheduler.get(f"{path}?limit=1&offset={offset}")
        assert page["data"] == events[offset:], page
        assert (page["limit"], page["offset"], page["total"]) == (1, offset, len(events)), page

        cli = scheduler.cli("run", "events", run_id, "--limit", "1", "--offset", str(offset), "--json")
        assert cli.returncode == 0, cli.stderr
        assert json.loads(cli.stdout) == page["data"], cli.stdout
        text = scheduler.cli("run", "events", run_id)
        assert text.returncode == 0, text.stderr
        assert "queued" in text.stdout and "succeeded" in text.stdout, text.stdout


if __name__ == "__main__":
    main()
