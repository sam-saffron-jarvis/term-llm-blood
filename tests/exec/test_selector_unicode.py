#!/usr/bin/env python3
"""Check UTF-8 through the PTY selector, refinement request, and selection."""

from selector_driver import ITEMS, Session


initial_command = "printf '%s' 'café 雪'"
initial_explanation = "Afficher le texte : café 雪."
selected_command = "printf '%s' 'résumé 東京 🦊' > unicode.txt"
selected_explanation = "Écrire le résultat : 東京 🦊."
initial = [dict(ITEMS[0], command=initial_command, explanation=initial_explanation), *ITEMS[1:]]
refined = [
    ITEMS[0],
    dict(ITEMS[1], command=selected_command, explanation=selected_explanation),
    ITEMS[2],
]

with Session(args=["--print-only"], rounds=[initial, refined], stdout_pipe=True) as s:
    s.expect(initial_command)
    s.expect(initial_explanation)
    s.expect("something else...")
    s.send(b"\x1b[B" * len(initial))
    s.send("café雪界")
    s.expect("café雪界")

    # Move over 界, remove the entire multibyte 雪, and insert a four-byte scalar.
    s.send(b"\x1b[D\x7f")
    s.send("🦊")
    s.expect("café🦊界")
    s.send(b"\r")

    s.expect(selected_command)
    s.expect(selected_explanation)
    s.expect("something else...")
    s.send(b"\x1b[B\r")
    status = s.finish()
    assert status == 0, (status, s.text)
    assert s.stdout == (selected_command + "\n").encode("utf-8"), s.stdout
    assert not (s.root / "unicode.txt").exists(), "print-only executed the command"
    assert len(s.requests) == 2, s.requests
    user_messages = [msg["content"] for msg in s.requests[1]["messages"] if msg["role"] == "user"]
    assert user_messages == ["I want to: count lines (café🦊界)"], user_messages

print("OK")
