#!/usr/bin/env python3
"""Visual Up/Down inside soft-wrapped narrow chat drafts.

Run with python3 -B tests/chat/test_session_visual_arrows.py ./term-llm.

The chat frame is one cell narrower than the PTY and the ``❯ `` prompt takes
two cells, so a W-column PTY gives the composer W - 3 cells per visual row.
Each case below types one logical line that soft-wraps (no newline protocol
matrix): Up/Down must move the caret between its visual rows before entering
history, edits must land on that caret, and the loopback user message must be
exactly the edited draft. Wide and combining clusters sit on word-wrap
boundaries, and one draft is live-resized narrower then wider before moving.
"""

import time
import unicodedata

from chat_driver import Chat

UP = b"\x1b[A"
DOWN = b"\x1b[B"
RIGHT = b"\x1b[C"
CTRL_A = b"\x01"
ENTER = b"\r"
ENV = {"NO_COLOR": "1"}
ROWS = 24

D1 = "abcd e\u0301界 fg"
D2 = "one 界e\u0301 two"
D3 = "ab 界e\u0301 cd ef"
D4 = "abc def ghi"


def room_for(cols):
    # Full width now; a 3+-cell composer spends 2 on "❯ ".
    return cols - 2


def empty_composer(cols):
    return ["❯ " + "Type a message..."[:room_for(cols)]]


def char_width(ch):
    if unicodedata.combining(ch) or ch in ("\u200d", "\ufe0f"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


class Cell:
    __slots__ = ("text", "rev")

    def __init__(self, text=" ", rev=False):
        self.text = text
        self.rev = rev


class Screen:
    """Small terminal model for the chat's CUP row painter and cursor SGR."""

    def __init__(self, raw, cols, rows):
        self.cols, self.rows = cols, rows
        self.grid = self._blank()
        self.r = self.c = 0
        self.rev = False
        self.visible = True
        self._feed(raw)

    def _blank(self):
        return [[Cell() for _ in range(self.cols)] for _ in range(self.rows)]

    def _next_row(self):
        self.r += 1
        if self.r >= self.rows:
            self.grid.pop(0)
            self.grid.append([Cell() for _ in range(self.cols)])
            self.r = self.rows - 1

    def _feed(self, raw):
        text = raw.decode("utf-8", "replace")
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                i = self._escape(text, i)
                continue
            i += 1
            if ch == "\r":
                self.c = 0
            elif ch == "\n":
                self._next_row()
            elif ch == "\b":
                self.c = max(0, self.c - 1)
            elif ord(ch) < 32 or ch == "\x7f":
                pass
            else:
                self._put(ch)

    def _put(self, ch):
        width = char_width(ch)
        if width == 0:
            if self.c > 0:
                self.grid[self.r][self.c - 1].text += ch
            return
        if self.c + width > self.cols:
            self._next_row()
            self.c = 0
        self.grid[self.r][self.c] = Cell(ch, self.rev)
        for k in range(1, width):
            self.grid[self.r][self.c + k] = Cell("", self.rev)
        self.c += width

    def _escape(self, text, i):
        n = len(text)
        if i + 1 >= n:
            return n
        kind = text[i + 1]
        if kind == "[":
            j = i + 2
            while j < n and not ("@" <= text[j] <= "~"):
                j += 1
            if j >= n:
                return n
            self._csi(text[i + 2:j], text[j])
            return j + 1
        if kind == "]" or kind in "PX^_":
            j = i + 2
            while j < n:
                if text[j] == "\x07":
                    return j + 1
                if text[j] == "\x9c":
                    return j + 1
                if text[j] == "\x1b" and j + 1 < n and text[j + 1] == "\\":
                    return j + 2
                j += 1
            return n
        return min(i + 2, n)

    def _csi(self, params, final):
        private = params.startswith("?")
        if params == "?25" and final in "hl":
            self.visible = final == "h"
        elif final in "Hf":
            parts = params.split(";")
            row = int(parts[0]) if parts[0] else 1
            col = int(parts[1]) if len(parts) > 1 and parts[1] else 1
            self.r = min(max(row - 1, 0), self.rows - 1)
            self.c = min(max(col - 1, 0), self.cols - 1)
        elif final == "J" and params in ("2", "3"):
            self.grid = self._blank()
            self.r = self.c = 0
        elif final == "K":
            if params == "2":
                self.grid[self.r] = [Cell() for _ in range(self.cols)]
            elif params in ("", "0"):
                for c in range(self.c, self.cols):
                    self.grid[self.r][c] = Cell()
        elif final == "m" and not private:
            for part in params.split(";"):
                code = int(part) if part.isdigit() else 0
                if code == 7:
                    self.rev = True
                elif code in (0, 27):
                    self.rev = False
        elif private and final in "hl" and "1049" in params:
            self.grid = self._blank()
            self.r = self.c = 0
            self.rev = False

    def lines(self):
        return ["".join(cell.text for cell in row).rstrip()
                for row in self.grid]

    def cursor_groups(self):
        if not self.visible or any(c.rev for line in self.grid for c in line):
            return []
        return [(self.r, self.c, self.grid[self.r][self.c].text)]


def layout(screen, cols):
    """Composer rows between the two rules, plus the first absolute row."""
    lines = screen.lines()
    rule = "─" * cols
    rules = [i for i, line in enumerate(lines) if line == rule]
    if len(rules) < 2:
        return None
    top = rules[-2] + 1
    return lines[top:rules[-1]], top, lines


def composer_cursor(screen, cols):
    found = layout(screen, cols)
    if found is None:
        return None
    composer, top, _ = found
    groups = screen.cursor_groups()
    if len(groups) != 1:
        return ("groups", groups)
    row, col, text = groups[0]
    if not top <= row < top + len(composer):
        return ("outside", (row, col, text))
    return (row - top, col, text)


def wait_until(s, cols, rows, label, predicate, timeout=6):
    end = time.monotonic() + timeout
    while True:
        s.read(.02)
        screen = Screen(s.raw, cols, rows)
        if predicate(screen):
            return
        if s.code is not None:
            raise AssertionError((label, "chat exited", s.code, s.text[-900:]))
        if time.monotonic() >= end:
            raise AssertionError((label, screen.lines()[-12:],
                                  s.text[-900:]))


def wait_composer(s, cols, rows, expected, timeout=6):
    def check(screen):
        found = layout(screen, cols)
        return found is not None and found[0] == expected
    wait_until(s, cols, rows, ("composer", expected), check, timeout)


def wait_cursor(s, cols, rows, expected, timeout=6):
    wait_until(s, cols, rows, ("cursor", expected),
               lambda screen: composer_cursor(screen, cols) == expected,
               timeout)


def wait_idle(s, cols, rows, timeout=6):
    expected = empty_composer(cols)

    def check(screen):
        found = layout(screen, cols)
        if found is None or found[0] != expected:
            return False
        _, _, lines = found
        if not lines or lines[-1] != "fixture":
            return False
        return composer_cursor(screen, cols) == (0, 2, "T")
    wait_until(s, cols, rows, "idle", check, timeout)


def wait_reply(s, cols, rows, marker, timeout=8):
    wait_until(s, cols, rows, ("reply", marker),
               lambda screen: marker in "\n".join(screen.lines()), timeout)
    wait_idle(s, cols, rows, timeout)


def wait_requests(s, count, timeout=8):
    end = time.monotonic() + timeout
    while len(s.requests) < count and time.monotonic() < end:
        s.read(.02)
    assert len(s.requests) == count, (
        "wrong request count", count, len(s.requests))
    return s.requests[count - 1]


def last_user(body):
    messages = body.get("messages") or []
    assert messages and messages[-1].get("role") == "user", messages[-2:]
    return messages[-1].get("content")


def type_draft(s, cols, rows, text, expected):
    s.send(text)
    wait_composer(s, cols, rows, expected)


def case_soft_wrap_up_and_down():
    cols, rows = 10, ROWS
    with Chat(turns=[["REPLY-1"], ["REPLY-2"], ["REPLY-3"]],
              start=.04, gap=.02, cols=cols, rows=rows, env=ENV) as s:
        wait_idle(s, cols, rows)
        s.send("seed prompt\r")
        assert last_user(wait_requests(s, 1)) == "seed prompt"
        wait_reply(s, cols, rows, "REPLY-1")

        # One logical line, two visual rows; Up stays inside the draft.
        type_draft(s, cols, rows, D1, ["❯ abcd e\u0301界", "❯  fg"])
        wait_cursor(s, cols, rows, (1, 5, " "))
        s.send(UP)
        wait_cursor(s, cols, rows, (0, 5, "d"))
        assert len(s.requests) == 1, "Up sent a request"
        s.send("X")
        wait_composer(s, cols, rows, ["❯ abcXd", "❯ e\u0301界 fg"])
        assert len(s.requests) == 1, "editing sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 2)) == "abcXd e\u0301界 fg"
        wait_reply(s, cols, rows, "REPLY-2")

        # Down at the bottom row keeps the draft rather than recalling.
        type_draft(s, cols, rows, D1, ["❯ abcd e\u0301界", "❯  fg"])
        s.send(DOWN + b"Z")
        wait_composer(s, cols, rows, ["❯ abcd e\u0301界", "❯  fgZ"])
        assert len(s.requests) == 2, "Down sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 3)) == "abcd e\u0301界 fgZ"
        wait_reply(s, cols, rows, "REPLY-3")
        assert s.quit() == 0, "chat did not exit cleanly"


def case_word_wrap_wide_and_history():
    cols, rows = 8, ROWS
    d2_rows = ["❯ one", "❯ 界e\u0301", "❯ two"]
    with Chat(turns=[["REPLY-1"], ["REPLY-2"], ["REPLY-3"], ["REPLY-4"]],
              start=.04, gap=.02, cols=cols, rows=rows, env=ENV) as s:
        wait_idle(s, cols, rows)
        s.send("seed\r")
        assert last_user(wait_requests(s, 1)) == "seed"
        wait_reply(s, cols, rows, "REPLY-1")

        # Word wrap keeps the boundary space cursorable on the middle row.
        type_draft(s, cols, rows, D2, d2_rows)
        s.send(UP)
        wait_cursor(s, cols, rows, (1, 5, " "))
        assert len(s.requests) == 1, "Up sent a request"
        s.send("X")
        wait_composer(s, cols, rows,
                      ["❯ one", "❯ 界e\u0301X", "❯ two"])
        assert len(s.requests) == 1, "editing sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 2)) == "one 界e\u0301X two"
        wait_reply(s, cols, rows, "REPLY-2")

        # Two Ups still stay inside the three visual rows.
        type_draft(s, cols, rows, D2, d2_rows)
        s.send(UP + UP)
        wait_cursor(s, cols, rows, (0, 5, " "))
        assert len(s.requests) == 2, "Up sent a request"
        s.send("Z")
        wait_composer(s, cols, rows,
                      ["❯ oneZ", "❯ 界e\u0301", "❯ two"])
        assert len(s.requests) == 2, "editing sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 3)) == "oneZ 界e\u0301 two"
        wait_reply(s, cols, rows, "REPLY-3")

        # A third Up at the top visual row enters history with the latest text.
        type_draft(s, cols, rows, D2, d2_rows)
        s.send(UP + UP + UP)
        wait_composer(s, cols, rows,
                      ["❯ oneZ", "❯ 界e\u0301", "❯ two"])
        assert len(s.requests) == 3, "history recall sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 4)) == "oneZ 界e\u0301 two"
        wait_reply(s, cols, rows, "REPLY-4")
        assert s.quit() == 0, "chat did not exit cleanly"


def case_resize_changes_visual_rows():
    narrow, wide, rows = 8, 12, ROWS
    d3_narrow = ["❯ ab 界e\u0301", "❯  cd ef", "❯"]
    with Chat(turns=[["REPLY-1"], ["REPLY-2"], ["REPLY-3"]],
              start=.04, gap=.02, cols=narrow, rows=rows, env=ENV) as s:
        wait_idle(s, narrow, rows)
        s.send("seed\r")
        assert last_user(wait_requests(s, 1)) == "seed"
        wait_reply(s, narrow, rows, "REPLY-1")

        # Six cells wide: a full logical line defers its end cursor to row three.
        type_draft(s, narrow, rows, D3, d3_narrow)
        wait_cursor(s, narrow, rows, (2, 2, " "))
        s.send(UP)
        wait_cursor(s, narrow, rows, (1, 2, " "))
        assert len(s.requests) == 1, "Up sent a request"
        s.send("X")
        wait_composer(s, narrow, rows,
                      ["❯ ab", "❯ 界e\u0301X", "❯ cd ef"])
        assert len(s.requests) == 1, "editing sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 2)) == "ab 界e\u0301X cd ef"
        wait_reply(s, narrow, rows, "REPLY-2")

        # A live resize rewraps the draft; the next Up uses the new rows.
        type_draft(s, narrow, rows, D3, d3_narrow)
        s.resize(wide, rows)
        wait_composer(s, wide, rows, ["❯ ab 界e\u0301 cd", "❯ ef"])
        assert len(s.requests) == 2, "resize sent a request"
        wait_cursor(s, wide, rows, (1, 4, " "))
        s.send(UP)
        wait_cursor(s, wide, rows, (0, 4, " "))
        assert len(s.requests) == 2, "Up after resize sent a request"
        s.send("X")
        wait_composer(s, wide, rows, ["❯ abX 界e\u0301 cd", "❯  ef"])
        assert len(s.requests) == 2, "editing after resize sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 3)) == "abX 界e\u0301 cd ef"
        wait_reply(s, wide, rows, "REPLY-3")
        assert s.quit() == 0, "chat did not exit cleanly"


def case_history_restores_draft_caret():
    cols, rows = 10, ROWS
    with Chat(turns=[["REPLY-1"], ["REPLY-2"]],
              start=.04, gap=.02, cols=cols, rows=rows, env=ENV) as s:
        wait_idle(s, cols, rows)
        s.send("history seed\r")
        assert last_user(wait_requests(s, 1)) == "history seed"
        wait_reply(s, cols, rows, "REPLY-1")

        type_draft(s, cols, rows, D4, ["❯ abc def", "❯ ghi"])
        s.send(CTRL_A)
        wait_cursor(s, cols, rows, (0, 2, "a"))
        s.send(RIGHT + RIGHT)
        wait_cursor(s, cols, rows, (0, 4, "c"))
        assert len(s.requests) == 1, "cursor moves sent a request"

        # Up at the top visual row recalls history; Down restores draft+caret.
        s.send(UP)
        wait_composer(s, cols, rows, ["❯ history", "❯ seed"])
        assert len(s.requests) == 1, "recall sent a request"
        s.send(DOWN)
        wait_composer(s, cols, rows, ["❯ abc def", "❯ ghi"])
        wait_cursor(s, cols, rows, (0, 4, "c"))
        assert len(s.requests) == 1, "restoring the draft sent a request"
        s.send("X")
        wait_composer(s, cols, rows, ["❯ abXc def", "❯  ghi"])
        assert len(s.requests) == 1, "editing sent a request"
        s.send(ENTER)
        assert last_user(wait_requests(s, 2)) == "abXc def ghi"
        wait_reply(s, cols, rows, "REPLY-2")
        assert s.quit() == 0, "chat did not exit cleanly"


def main():
    case_soft_wrap_up_and_down()
    case_word_wrap_wide_and_history()
    case_resize_changes_visual_rows()
    case_history_restores_draft_caret()
    print("OK: visual Up/Down stays in soft-wrapped narrow drafts, edits at "
          "the resulting caret, and survives resize before entering history")


if __name__ == "__main__":
    main()
