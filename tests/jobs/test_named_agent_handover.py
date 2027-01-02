#!/usr/bin/env python3
"""A named job can use one configured replacement without spending a turn on the refusal."""
import json
import sys

from scheduler_fixture import Scheduler, job as program_job

from named_agent_job_fixture import Fixture
from refusal_fixture import Lab, WHY, answer, policy

with Lab() as lab, Fixture(sys.argv[1], autostart=False) as jobs:
    for rule, key, success in [("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False),
                               ("backup", "''", False)]:
        lab.configure([policy()], f"    on_refusal: {rule}\n", key=key, target=[answer("job target answer")])
        jobs.config.write_bytes(lab.config.read_bytes())
        jobs.config.chmod(0o600)
        jobs.start()
        try:
            job = jobs.create(jobs.job(f"handover-{key}-{rule}", runner_config={
                "provider": "primary", "model": "fixture-model", "max_turns": 1}))
            rid = jobs.trigger(job["id"])["id"]
            run = jobs.wait(rid)
            assert (run["status"] == "succeeded") == success, run
            if success:
                assert run["response"] == "job target answer" and run["turn_count"] == 1, run
                assert lab.sides == ["source", "target"], lab.requests
                assert lab.requests[0][1]["input"] == lab.requests[1][1]["input"], lab.requests
            else:
                assert lab.sides == ["source"] and not run.get("response"), (run, lab.requests)
                assert "provider refused" in run["error"], run
                assert ("refusal handover failed" in run["error"]) == (key == "''"), run
        finally:
            jobs.stop()
print("OK: named jobs switch only on exact rules and preserve turn limits and error isolation")

# The separate text-only runner delegates inference to ask without a tool grant.
with Lab() as lab, Scheduler(sys.argv[1]) as jobs:
    for index, (rule, key, success) in enumerate([
            ("backup", "fixture-key", True), ("{policy: backup}", "fixture-key", False), ("backup", "''", False)]):
        lab.configure([policy()], f"    on_refusal: {rule}\n", key=key, target=[answer("unnamed job target")])
        jobs.config.write_bytes(lab.config.read_bytes())
        definition = program_job(name=f"unnamed-{index}")
        definition.update(runner_type="llm", runner_config={"provider": "primary", "model": "fixture-model",
            "instructions": "Run a text-only fixture", "cwd": str(jobs.root)})
        scheduled = jobs.create(definition)
        run = jobs.wait(jobs.trigger(scheduled["id"])["id"])
        assert (run["status"] == "succeeded") == success, (run, lab.sides)
        if success:
            assert run["response"].strip() == "unnamed job target" and lab.sides == ["source", "target"], run
            assert all(not req.get("tools") for _, req in lab.requests), lab.requests
        else:
            assert lab.sides == ["source"] and WHY in run.get("stderr", run.get("error", "")), run
print("OK: unnamed jobs use the same opt-in handover with no provider tool grants")
