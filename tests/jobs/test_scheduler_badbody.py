import sys

from scheduler_fixture import Scheduler, job


def main():
    cases = [
        ("shell-option", {"shell": True}, {}),
        ("env-option", {"env": {"A20_TEST": "synthetic"}}, {}),
        ("scalar-args", {"args": "HELLO"}, {}),
        ("nonstring-arg", {"args": ["HELLO", 7]}, {}),
        ("unknown-runner", {}, {"runner_type": "unknown"}),
    ]
    for label, value in [
        ("zero", 0), ("negative", -1), ("too-large", 86401),
        ("fraction", 1.5), ("string", "300"), ("bool", True), ("null", None),
    ]:
        cases.append((f"timeout-{label}", {}, {"timeout_seconds": value}))

    with Scheduler(sys.argv[1]) as s:
        control = s.create(job("valid-control"))
        for label, config, fields in cases:
            payload = job(label)
            payload["runner_config"].update(config)
            payload.update(fields)
            status, response = s.api("POST", "/v2/jobs", payload)
            assert 400 <= status < 500, (label, status, response)
            listing = s.get("/v2/jobs")
            assert listing["total"] == 1, (label, listing)
            assert [item["id"] for item in listing["data"]] == [control["id"]], (label, listing)


if __name__ == "__main__":
    main()
