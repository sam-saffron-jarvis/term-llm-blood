#!/usr/bin/env python3
"""Verify exec and selector Info spinner suppression, selection, cancellation, and positive control.

Run: python3 -B tests/ask/test_spinner_exec.py ./term-llm
"""

import time

from info_viewer_driver import Info
from selector_driver import ITEMS, Session

MARKER = "spinner-exec-sentinel.txt"
MENU = "something else..."
HELP_TEXT = "Counts lines in the orders file."
UNREACHABLE_HELP = "This delayed help response should never appear."
ROWS = 24
BOTTOM_ROW_REDRAW = f"\x1b[{ROWS};1H\x1b[2K".encode()

ITEMS_SAFE = [
    dict(item, command=f"printf '%s' {index} > {MARKER}")
    for index, item in enumerate(ITEMS, 1)
]
SECOND = ITEMS_SAFE[1]["command"]


def braille_chars(text: str) -> list[str]:
    return [ch for ch in text if "\u2800" <= ch <= "\u28ff"]


def assert_no_execution(session: Session, label: str) -> None:
    assert not (session.root / MARKER).exists(), (label, "suggested command executed")


def assert_cursor_visible(raw: bytes, label: str) -> None:
    last_hide = raw.rfind(b"\x1b[?25l")
    assert last_hide == -1 or raw.rfind(b"\x1b[?25h") > last_hide, (label, raw[-400:])


def assert_alt_screen_balanced(raw: bytes, label: str) -> None:
    enter = raw.rfind(b"\x1b[?1049h")
    leave = raw.rfind(b"\x1b[?1049l")
    assert enter == -1 or leave > enter, (label, raw[-400:])


def wait_raw(session: Session, needle: bytes, start: int, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        session.read(0.04)
        if needle in session.raw[start:]:
            return
        if session.closed:
            break
    raise AssertionError(f"missing {needle!r} after offset {start}: {session.raw[start:][-400:]!r}")


def drain_for(session: Session, duration: float) -> None:
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        session.read(0.05)
        if session.closed:
            break


def test_positive_control() -> None:
    """With spinner enabled, both exec fetch and selector Info animate Braille frames."""
    with Info(
        args=["--print-only"],
        items=ITEMS_SAFE,
        delay=1.2,
        rows=ROWS,
        parts=[HELP_TEXT],
        start=0.9,
    ) as s:
        s.expect("Thinking")
        s.expect("esc to cancel")
        s.expect("Thinking 1s")
        assert MENU not in s.text, s.text
        exec_braille = set(braille_chars(s.text))
        assert len(exec_braille) >= 2, ("exec spinner did not animate", exec_braille, s.text)

        s.expect(MENU)
        assert_no_execution(s, "positive control before info")

        info_text_start = len(s.text)
        info_raw_start = len(s.raw)
        s.send("i")
        s.expect("Generating help...")
        s.expect(HELP_TEXT)
        s.expect("q/Esc/Enter to exit")

        info_text = s.text[info_text_start:]
        info_raw = s.raw[info_raw_start:]
        assert HELP_TEXT.encode() in info_raw, ("help text missing from raw stream", info_raw[-400:])
        loading_raw = info_raw.partition(HELP_TEXT.encode())[0]
        info_braille = set(braille_chars(info_text))
        assert len(info_braille) >= 2, ("info spinner did not animate", info_braille, info_text)
        assert loading_raw.count(BOTTOM_ROW_REDRAW) >= 2, (
            "expected animated bottom-row updates during info loading",
            loading_raw.count(BOTTOM_ROW_REDRAW),
        )

        s.leave("q")
        s.send(b"\x1b[B")
        s.expect(f"> {SECOND}")
        s.send(b"\r")
        assert s.finish() == 0, s.text
        assert s.stdout == f"{SECOND}\n".encode(), s.stdout
        assert len(s.requests) == 2, s.requests
        assert_no_execution(s, "positive control selection")
        assert_cursor_visible(s.raw, "positive control")
        assert_alt_screen_balanced(s.raw, "positive control")

    # Positive control: cancelling during active exec spinner exits promptly without running anything.
    with Session(items=ITEMS_SAFE, delay=8, stdout_pipe=True) as s:
        s.expect("Thinking")
        s.expect("esc to cancel")
        s.expect("Thinking 1s")
        s.send(b"\x1b")
        assert s.finish(timeout=3) == 0, s.text
        assert s.stdout == b"", s.stdout
        assert MENU not in s.text, s.text
        assert len(s.requests) == 1, s.requests
        assert_no_execution(s, "positive control cancel")
        assert_cursor_visible(s.raw, "positive control cancel")


def test_suppressed_exec_and_info_selection(label: str, args: list[str], env: dict[str, str] | None) -> None:
    """Suppression disables animation on both exec fetch and selector Info while keeping selection working."""
    with Info(
        args=[*args, "--print-only"],
        items=ITEMS_SAFE,
        delay=0.8,
        rows=ROWS,
        env=env,
        parts=[HELP_TEXT],
        start=0.8,
    ) as s:
        s.expect(MENU)
        exec_text = s.text
        assert "Thinking" not in exec_text, (label, exec_text)
        assert "esc to cancel" not in exec_text, (label, exec_text)
        assert braille_chars(exec_text) == [], (label, "Braille spinner on exec fetch", exec_text)
        assert_no_execution(s, f"{label} before info")

        info_text_start = len(s.text)
        info_raw_start = len(s.raw)
        s.send("i")
        s.expect(HELP_TEXT)
        s.expect("q/Esc/Enter to exit")

        info_text = s.text[info_text_start:]
        info_raw = s.raw[info_raw_start:]
        assert HELP_TEXT.encode() in info_raw, (label, "help text missing from raw stream")
        loading_raw = info_raw.partition(HELP_TEXT.encode())[0]
        assert braille_chars(info_text) == [], (label, "Braille spinner on Info screen", info_text)
        assert loading_raw.count(BOTTOM_ROW_REDRAW) <= 1, (
            label,
            "animated bottom-row redraws during suppressed Info loading",
            loading_raw.count(BOTTOM_ROW_REDRAW),
        )
        assert "Thinking" not in s.text, (label, s.text)
        assert "esc to cancel" not in s.text, (label, s.text)

        s.leave("q")
        s.send(b"\x1b[B")
        s.expect(f"> {SECOND}")
        s.send(b"\r")
        assert s.finish() == 0, (label, s.text)
        assert s.stdout == f"{SECOND}\n".encode(), (label, s.stdout)
        assert len(s.requests) == 2, (label, s.requests)
        assert_no_execution(s, f"{label} selection")
        assert_cursor_visible(s.raw, label)
        assert_alt_screen_balanced(s.raw, label)


def test_suppressed_cancellation(
    label: str,
    args: list[str],
    env: dict[str, str] | None,
    info_dismiss_key: bytes,
    selector_cancel_key: bytes,
) -> None:
    """Suppression still allows cancelling loading Info and cancelling the selector without executing."""
    with Info(
        args=args,
        items=ITEMS_SAFE,
        delay=0.6,
        rows=ROWS,
        env=env,
        parts=[UNREACHABLE_HELP],
        start=12,
    ) as s:
        s.expect(MENU)
        assert "Thinking" not in s.text, (label, s.text)
        assert "esc to cancel" not in s.text, (label, s.text)
        assert braille_chars(s.text) == [], (label, "Braille spinner on exec fetch", s.text)

        info_text_start = len(s.text)
        info_raw_start = len(s.raw)
        s.send("i")
        wait_raw(s, b"\x1b[?1049h", info_raw_start)
        drain_for(s, 0.5)

        info_text = s.text[info_text_start:]
        info_raw = s.raw[info_raw_start:]
        assert braille_chars(info_text) == [], (label, "Braille spinner on loading Info", info_text)
        assert info_raw.count(BOTTOM_ROW_REDRAW) <= 1, (
            label,
            "animated bottom-row redraws on loading Info",
            info_raw.count(BOTTOM_ROW_REDRAW),
        )

        s.send(info_dismiss_key)
        s.expect(MENU, timeout=3)
        assert UNREACHABLE_HELP not in s.text, (label, "delayed help arrived before dismissal")

        s.send(selector_cancel_key)
        assert s.finish(timeout=3) == 0, (label, s.text)
        assert s.stdout == b"", (label, s.stdout)
        assert len(s.requests) == 2, (label, s.requests)
        assert_no_execution(s, f"{label} cancellation")
        assert_cursor_visible(s.raw, f"{label} cancellation")
        assert_alt_screen_balanced(s.raw, f"{label} cancellation")


def main() -> None:
    test_positive_control()
    for label, args, env in (
        ("--no-spinner", ["--no-spinner"], None),
        ("TERM_LLM_NO_SPINNER=1", [], {"TERM_LLM_NO_SPINNER": "1"}),
        ("CI=1", [], {"CI": "1"}),
    ):
        test_suppressed_exec_and_info_selection(label, args, env)

    test_suppressed_cancellation("--no-spinner", ["--no-spinner"], None, b"\x1b", b"\x03")
    test_suppressed_cancellation(
        "TERM_LLM_NO_SPINNER=1", [], {"TERM_LLM_NO_SPINNER": "1"}, b"q", b"\x1b"
    )
    print("OK")


if __name__ == "__main__":
    main()
