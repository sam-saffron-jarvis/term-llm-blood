"""A40: only successful turns advance the saved provider/model pair."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from test_model_switch_journey import ANSWERS, FIRST, OTHER_DEFAULT, PROMPTS, SELECTOR, TARGET
from test_model_switch_journey import Route, chat, check_request

FAILED = "A40 synthetic request that fails"
RESUMED = ("A40 prompt after resuming", "A40 resumed fixture reply")


def snapshot(path, go_schema):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if not go_schema:
            (metadata,) = db.execute(
                "SELECT id, number, provider, provider, model, updated_at FROM blood_sessions"
            ).fetchall()
            turns = db.execute(
                "SELECT session_number, user_text, assistant_text FROM blood_turns ORDER BY seq"
            ).fetchall()
            assert all(number == metadata[1] for number, _, _ in turns)
            return metadata, [message for _, user, assistant in turns
                              for message in (("user", user), ("assistant", assistant))]
        (metadata,) = db.execute(
            "SELECT id, number, provider, provider_key, model, updated_at FROM sessions"
        ).fetchall()
        messages = db.execute(
            "SELECT session_id, role, parts FROM messages ORDER BY sequence"
        ).fetchall()
    assert all(sid == metadata[0] for sid, _, _ in messages), "a saved message changed sessions"
    return metadata, [(role, "".join(part["Text"] for part in json.loads(parts)))
                      for _, role, parts in messages]


def run(executable, go_schema):
    with tempfile.TemporaryDirectory(prefix="term-llm-a40-saved-", dir="/tmp") as temp, \
            Route((FIRST,), ANSWERS[0]) as first, \
            Route((TARGET, OTHER_DEFAULT), ANSWERS[1], fail_first=True) as other:
        root = Path(temp)
        path = root / "history.db"
        if go_schema:
            subprocess.run([executable, "db", "init", "sessions", str(path)],
                           cwd=root, env={"HOME": temp, "XDG_CONFIG_HOME": temp,
                                          "XDG_DATA_HOME": temp, "TMPDIR": temp},
                           check=True, capture_output=True, timeout=10)
        with chat(executable, root, first, other, session_db=path) as tty:
            tty.paint(0, "Type a message")
            offset = len(tty.raw)
            tty.send(PROMPTS[0] + "\r")
            tty.answer(offset, ANSWERS[0], 39)
            original = snapshot(path, go_schema)
            metadata, dialogue = original
            assert metadata[2:5] == ("ollama", "ollama", FIRST), "wrong initial saved route"
            assert dialogue == [("user", PROMPTS[0]), ("assistant", ANSWERS[0])]

            offset = len(tty.raw)
            tty.send(f"/model {SELECTOR}\r")
            tty.paint(offset, f"Switched model to {SELECTOR}")
            assert snapshot(path, go_schema) == original, "/model alone changed the saved session"
            assert not other.requests(), "/model unexpectedly sent an inference"

            offset = len(tty.raw)
            tty.send(FAILED + "\r")
            tty.answer(offset, "HTTP 503", 40)
            assert snapshot(path, go_schema) == original, "a failed turn changed the saved session"
            check_request(other.requests(), TARGET, dialogue + [("user", FAILED)])

            offset = len(tty.raw)
            tty.send(PROMPTS[1] + "\r")
            tty.answer(offset, ANSWERS[1], 41)
            tty.quit()

        latest, retained = snapshot(path, go_schema)
        assert latest[:2] == metadata[:2], "the successful turn changed session identity"
        assert latest[2:5] == ("other", "other", TARGET), "saved provider and model did not advance together"
        assert retained == dialogue + [("user", PROMPTS[1]), ("assistant", ANSWERS[1])]
        check_request(first.requests(), FIRST, dialogue[:1])
        assert len(other.requests()) == 2, "expected one failed and one successful target inference"
        check_request(other.requests()[1:], TARGET, dialogue + [("user", PROMPTS[1])])

        # Resuming under a different launch provider without /model must not
        # overwrite the saved provider. The transcript still appends on its ID.
        resumed_root = root / "resumed"
        resumed_root.mkdir(mode=0o700)
        with Route((FIRST,), RESUMED[1]) as first, \
                Route((TARGET, OTHER_DEFAULT), ANSWERS[1]) as other:
            with chat(executable, resumed_root, first, other, session_db=path, resume=latest[0]) as tty:
                tty.paint(0, ANSWERS[1], "Type a message")
                offset = len(tty.raw)
                tty.send(RESUMED[0] + "\r")
                tty.answer(offset, RESUMED[1], 39)
                tty.quit()
            check_request(first.requests(), FIRST, retained + [("user", RESUMED[0])])
            assert not other.requests(), "resume unexpectedly selected the stored route"
        resumed, final = snapshot(path, go_schema)
        assert resumed[:4] == latest[:4], "resume rewrote the saved provider or session identity"
        assert resumed[4] == FIRST, "resume did not save the latest model"
        assert final == retained + [("user", RESUMED[0]), ("assistant", RESUMED[1])]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: test_model_switch_saved.py /absolute/executable")
    for go_schema in (False, True):
        run(sys.argv[1], go_schema)
    print("OK: private Blood and Go-format stores advanced route only after a successful switched turn; resume retained the saved provider")
