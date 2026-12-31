import sys

from scheduler_fixture import Scheduler, job


def test_patch(s):
    payload = job(name="before patch", args=["original argument"])
    payload["enabled"] = True
    created = s.create(payload)
    path = f"/v2/jobs/{created['id']}"
    original = s.get(path)
    assert original["name"] == "before patch", original
    assert original["enabled"] is True, original

    def assert_job(doc, name, enabled):
        assert doc["name"] == name, doc
        assert doc["enabled"] is enabled, doc
        for key in ("id", "runner_type", "runner_config", "trigger_type", "trigger_config"):
            assert doc[key] == original[key], (key, original, doc)

    for patch, name, enabled in (
        ({"enabled": False}, "before patch", False),
        ({"name": "after patch"}, "after patch", False),
        ({"enabled": True}, "after patch", True),
    ):
        status, updated = s.api("PATCH", path, patch)
        assert status == 200, (status, updated)
        assert_job(updated, name, enabled)
        assert_job(s.get(path), name, enabled)

    before_invalid = s.get(path)
    status, error = s.api("PATCH", path, {
        "name": "must not be saved",
        "enabled": False,
        "runner_type": "program",
        "runner_config": {"command": "relative-command", "args": []},
    })
    assert status == 400, (status, error)
    after_invalid = s.get(path)
    assert after_invalid == before_invalid, (before_invalid, after_invalid)


if __name__ == "__main__":
    with Scheduler(sys.argv[1]) as scheduler:
        test_patch(scheduler)
