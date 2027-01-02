#!/usr/bin/env python3
"""Unlike Engine hosts, Go's edit executor streams directly from its provider."""
from refusal_fixture import Lab, answer, policy

PROPOSAL = """[FILE: sample.txt]
<<<<<<< SEARCH
synthetic fixture
=======
changed sample
>>>>>>> REPLACE
[/FILE]
"""

with Lab() as lab:
    for key in ("fixture-key", "''"):
        lab.configure([policy()], "    on_refusal: backup\n", key=key, target=[answer(PROPOSAL)])
        result = lab.run("edit", "Change the sample", "-f", "sample.txt", "--dry-run")
        assert result.returncode != 0 and lab.sides == ["source"], (result, lab.requests)
        assert (lab.root / "sample.txt").read_bytes() == b"synthetic fixture"
    lab.configure([answer(PROPOSAL)], "    on_refusal: backup\n")
    result = lab.run("edit", "Change the sample", "-f", "sample.txt")
    assert result.returncode == 0 and b"preview only" in result.stderr, result
    assert lab.sides == ["source"] and (lab.root / "sample.txt").read_bytes() == b"synthetic fixture"
print("OK: direct edit does not hand over or bypass apply approval")
