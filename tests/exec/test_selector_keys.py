#!/usr/bin/env python3
"""Exercise interactive selection: python3 -B tests/exec/test_selector_keys.py ./term-llm."""

from selector_driver import Session, ITEMS


FILES = ("first.txt", "second.txt", "third.txt")
STATUSES = (0, 0, 7)
SUGGESTIONS = [
    dict(
        item,
        command=f"wc -l < orders.txt > {name}; exit {status}",
        explanation=f"Write the line count to {name}.",
    )
    for item, name, status in zip(ITEMS, FILES, STATUSES, strict=True)
]
DOWN = b"\x1b[B"
UP = b"\x1b[A"


def exercise(moves):
    selected = moves[-1][1]
    with Session(items=SUGGESTIONS) as s:
        outputs = [s.root / name for name in FILES]
        s.expect("something else...")
        assert not any(path.exists() for path in outputs), "ran before navigation"
        for key, index in moves:
            s.send(key)
            s.expect("> " + SUGGESTIONS[index]["command"])
            assert not any(path.exists() for path in outputs), "ran before Enter"

        s.send(b"\r")
        status = s.finish()
        assert status == STATUSES[selected], (status, STATUSES[selected], s.text)
        for i, path in enumerate(outputs):
            if i == selected:
                assert path.is_file(), f"Enter did not run the selected command: {s.text!r}"
                assert path.read_bytes() == b"5\n", path
            else:
                assert not path.exists(), f"ran unselected command: {path.name}"


exercise([(DOWN, 1), (DOWN, 2), (UP, 1)])
exercise([("j", 1), ("k", 0), ("j", 1), ("j", 2)])
