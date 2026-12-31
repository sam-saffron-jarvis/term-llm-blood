import sys

from scheduler_fixture import Scheduler, job


def run_program(s, payload):
    payload["runner_config"]["cwd"] = str(s.root)
    created = s.create(payload)
    triggered = s.trigger(created["id"])
    result = s.wait(triggered["id"])
    assert result["status"] == "succeeded", result
    return result["stdout"]


def main():
    with Scheduler(sys.argv[1]) as s:
        assert s.root.is_absolute(), s.root
        stdout = run_program(s, job(name="explicit cwd", command="/usr/bin/pwd"))
        assert stdout == f"{s.root}\n", repr(stdout)

        words = ["two words", "", "  padded  ", "$((1 + 2))", "*"]
        stdout = run_program(s, job(name="literal argv", args=["<%s>\n", *words]))
        assert stdout == "".join(f"<{word}>\n" for word in words), repr(stdout)


if __name__ == "__main__":
    main()
