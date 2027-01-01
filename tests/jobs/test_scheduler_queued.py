import sys
import time

from scheduler_fixture import Scheduler, job


def main():
    with Scheduler(sys.argv[1]) as s:
        release = s.root / "release-first"
        marker = s.root / "second-ran"
        gate = (
            "import pathlib, sys, time\n"
            "deadline = time.monotonic() + 15\n"
            "while not pathlib.Path(sys.argv[1]).exists():\n"
            "    if time.monotonic() >= deadline:\n"
            "        sys.exit('timed out waiting for release')\n"
            "    time.sleep(0.01)\n"
        )
        first = s.create(job("first", sys.executable, ["-c", gate, str(release)]))
        second = s.create(job("second", "/usr/bin/touch", [str(marker)]))
        first_path = f"/v2/runs/{s.trigger(first['id'])['id']}"
        try:
            deadline = time.monotonic() + 6
            while True:
                active = s.get(first_path)
                if active["status"] != "queued":
                    break
                assert time.monotonic() < deadline, active
                time.sleep(0.02)
            assert active["status"] == "running", active
            queued = s.trigger(second["id"])
            second_path = f"/v2/runs/{queued['id']}"
            queued = s.get(second_path)
            assert queued["status"] == "queued", queued
            code, result = s.api("POST", second_path + "/cancel")
            assert code == 200, (code, result)
            cancelled = s.get(second_path)
            assert cancelled["status"] == "cancelled", cancelled
            active = s.get(first_path)
            assert active["status"] == "running", active
        finally:
            release.touch()

        completed = s.wait(active["id"])
        assert completed["status"] == "succeeded", completed
        probe = s.create(job("probe"))
        completed = s.wait(s.trigger(probe["id"])["id"])
        assert completed["status"] == "succeeded", completed
        cancelled = s.get(second_path)
        assert cancelled["status"] == "cancelled", cancelled
        assert not marker.exists(), "cancelled run executed"


if __name__ == "__main__":
    main()
