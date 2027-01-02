#!/usr/bin/env python3
"""A loop's next iteration uses the model that took over the prior request."""

from refusal_fixture import Lab, WHY, answer, policy

with Lab() as lab:
    for rule, key, success in [("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False),
                               ("backup", "''", False)]:
        lab.configure([policy(), policy()], f"    on_refusal: {rule}\n", key=key,
                      target=[answer("first target answer"), answer("next target answer")])
        result = lab.run("loop", "--max", "2", "--done-file", "done.txt:done", "Do a fixture iteration")
        if success:
            assert lab.sides == ["source", "target", "target"], (result, lab.requests)
            assert b"first target answer" in result.stdout and b"next target answer" in result.stdout, result
            assert lab.requests[0][1]["input"] == lab.requests[1][1]["input"], lab.requests
        else:
            assert lab.sides == ["source", "source"] and WHY.encode() in result.stderr, result
            assert (b"refusal handover failed" in result.stderr) == (key == "''"), result
print("OK: loop handover stays on the chosen route without retrying refused requests")
