import sys
import time

from scheduler_fixture import Scheduler, job


def main():
    with Scheduler(sys.argv[1]) as s:
        sleeper = s.create(job(name="sleeper", command="/usr/bin/sleep", args=["60"]))
        run = s.trigger(sleeper["id"])
        path = f"/v2/runs/{run['id']}"
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = s.get(path)
            if current["status"] == "running":
                break
            assert current["status"] in {"queued", "claimed"}, current
            time.sleep(0.05)
        else:
            raise AssertionError(f"sleep run did not start: {run['id']}")

        status, response = s.api("POST", f"{path}/cancel")
        assert status == 200, (status, response)
        cancelled = s.wait(run["id"])
        assert cancelled["status"] == "cancelled", cancelled

        followup = s.create(job(name="after-cancel", args=["AFTER_CANCEL"]))
        next_run = s.trigger(followup["id"])
        finished = s.wait(next_run["id"])
        assert finished["status"] == "succeeded", finished
        assert finished["stdout"] == "AFTER_CANCEL", finished


if __name__ == "__main__":
    main()
