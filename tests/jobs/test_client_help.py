import re
import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as fixture:
    for args, commands in (
        (("--help",), ("list", "get", "create", "update", "delete", "trigger",
                       "pause", "resume", "active", "runs", "run")),
        (("run", "--help"), ("get", "events", "cancel")),
    ):
        result = fixture.run(*args)
        assert result.returncode == 0, (args, result)
        for command in commands:
            assert re.search(rf"\b{command}\b", result.stdout), (args, command, result.stdout)
        assert not fixture.requests, (args, fixture.requests)
