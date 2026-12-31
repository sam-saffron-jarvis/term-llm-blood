#!/usr/bin/env python3
import json
import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    path = f.root / "job.yaml"
    path.write_text(
        """name: yaml-example
runner_config:
  steps:
    - args:
        - "hello: world"
        - "false"
        - "007"
      enabled: true
      retries: 3
    - args: [done]
      enabled: false
      retries: 0
""",
        encoding="utf-8",
    )

    result = f.run("create", "--file", str(path))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert len(f.requests) == 1, f.requests
    request = f.requests[0]
    assert (request["method"], request["path"]) == ("POST", "/ui/v2/jobs"), request
    expected = {
        "name": "yaml-example",
        "runner_config": {
            "steps": [
                {"args": ["hello: world", "false", "007"], "enabled": True, "retries": 3},
                {"args": ["done"], "enabled": False, "retries": 0},
            ],
        },
    }
    # Comparing JSON keeps booleans, integers, and floats distinct.
    assert json.dumps(request["body"], sort_keys=True) == json.dumps(expected, sort_keys=True), request
