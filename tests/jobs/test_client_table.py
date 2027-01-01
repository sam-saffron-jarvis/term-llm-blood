"""Exercise the native jobs client's human-readable tables."""

import re
import sys

from jobs_fixture import Jobs


TERMINAL_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def table(fixture, *args):
    result = fixture.run(*args)
    assert result.returncode == 0, (args, result.returncode, result.stderr)
    assert not TERMINAL_CONTROLS.search(result.stdout), (args, repr(result.stdout))
    return result.stdout


if __name__ == "__main__":
    name = "京都レポート"
    stamp = "2026-01-02T03:04:05Z"
    with Jobs(sys.argv[1]) as f:
        f.jobs = [{
            "id": "job_1",
            "name": f"\x1b[31m{name}\x1b[0m",
            "enabled": True,
            "created_at": stamp,
        }]
        f.runs = [{
            "id": "run_1",
            "job_id": "job_1",
            "job_name": f"\x1b[31m{name}\x1b[0m",
            "status": "running",
            "created_at": stamp,
            "started_at": stamp,
        }]

        listed = table(f, "list")
        assert name in listed, listed

        for action in ("runs", "active"):
            output = table(f, action)
            assert any((name if action=="active" else "job_1") in row and "running" in row.lower()
                       for row in output.splitlines()), (action, output)
