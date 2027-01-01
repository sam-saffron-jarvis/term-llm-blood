import json
from pathlib import Path
import subprocess
import sys
import tempfile


ROW = {
    "timestamp": "2026-12-27T12:00:00Z",
    "provider": "fixture-provider",
    "model": "fixture-model",
    "input_tokens": 20,
    "output_tokens": 10,
    "cost_usd": 0.25,
}


def check_case(executable, case):
    with tempfile.TemporaryDirectory(prefix="a44-usage-empty-") as temp:
        root = Path(temp)
        home, cwd, data = (root / name for name in ("home", "cwd", "data"))
        config = root / "config" / "term-llm" / "config.yaml"
        for directory in (home, cwd, data, config.parent):
            directory.mkdir(parents=True)
        config.write_text("{}\n", encoding="utf-8")
        env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(data),
            "XDG_STATE_HOME": str(root / "state"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_RUNTIME_DIR": str(root / "runtime"),
            "TERM_LLM_CONFIG": str(config),
            "TZ": "UTC",
        }
        usage = data / "term-llm" / "usage"
        if case == "wrong-type":
            usage.parent.mkdir()
            usage.write_text(json.dumps(ROW) + "\n", encoding="utf-8")
        elif case != "missing":
            usage.mkdir(parents=True)
            if case == "no-match":
                (usage / "2026-12-27.jsonl").write_text(
                    json.dumps(ROW) + "\n", encoding="utf-8"
                )
        before = set(root.rglob("*"))

        def run(*flags, day="20261228"):
            result = subprocess.run(
                [executable, "usage", "-p", "term-llm", "--since", day, "--until", day, *flags],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            after = set(root.rglob("*"))
            assert after == before, (case, flags, "filesystem changed", after - before, before - after)
            return result

        if case == "no-match":
            # Prove that the fixture row is readable before asserting that a
            # different date produces no usage.
            matching = run("--json", day="20261227")
            assert matching.returncode == 0, (case, matching)
            totals = json.loads(matching.stdout)["totals"]
            assert totals["totalTokens"] == 30 and totals["totalCost"] == 0.25, totals

        for flags in (("--json",), ()):
            result = run(*flags)
            if case == "wrong-type":
                assert result.returncode != 0, (case, result)
                assert result.stdout == "", (case, result)
                assert "usage" in result.stderr.lower(), (case, result)
            else:
                assert result.returncode == 0, (case, result)
                if flags:
                    assert json.loads(result.stdout) == {"daily": [], "totals": {}}, (case, result)
                else:
                    assert "no usage data found" in result.stdout.lower(), (case, result)


if __name__ == "__main__":
    executable = sys.argv[1]
    assert Path(executable).is_absolute(), "pass an absolute executable path"
    for case in ("missing", "empty", "no-match", "wrong-type"):
        check_case(executable, case)
