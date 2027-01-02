#!/usr/bin/env python3
"""Resume-scoped prompt recall in a real PTY: python3 -B tests/chat/test_session_history_switch.py ./term-llm.

Seeds two different saved ask transcripts (#1 alpha, #2 beta) through the
synthetic loopback Responses proxy, then drives the actual chat executable:

- fresh `--resume=#1` seeds only alpha's completed prompts, oldest first;
- Up/Down traverse the seeded view and Down restores the exact draft text and
  cursor (verified by editing at the restored caret and checking the wire);
- a missing `/resume` selector keeps the active view's recall and imports
  nothing from beta;
- `/new` clears recall before the next submitted prompt;
- previewing alpha from beta's `/resume` browser cannot import prompts;
- an in-chat `/resume #1` switch replaces beta's seed with alpha's view only;
- `/tree` branching through turn 3 seeds only the branched prefix, excluding
  turn 4, and replayed history matches that prefix;
- a browser switch back to beta reseeds only beta's two prompts.

All inference goes to the loopback fixture; session reads use the real CLI.
"""

import json
from pathlib import Path
import re
import sys
import time

from chat_driver import Chat
from chatgpt_driver import GPT

UP = "\x1b[A"
DOWN = "\x1b[B"
LEFT = "\x1b[D"
ESC = "\x1b"
ENTER = "\r"
HINT = "Type a message..."
SESSION_ROW = re.compile(
    r"^#([1-9][0-9]*) ([0-9]{8}-[0-9]{6}-[0-9a-f]{16})\b", re.M
)

ALPHA = [
    "AlphaOrchardPromptOne",
    "AlphaOrchardPromptTwo",
    "AlphaOrchardPromptThree",
]
ALPHA_REPLIES = [
    "AlphaOrchardAnswerOne",
    "AlphaOrchardAnswerTwo",
    "AlphaOrchardAnswerThree",
]
BETA = [
    "BetaHarborPromptOne",
    "BetaHarborPromptTwo",
]
BETA_REPLIES = [
    "BetaHarborAnswerOne",
    "BetaHarborAnswerTwo",
]
DRAFT = "draft-abc"
EDITED_DRAFT = "draft-Zabc"
FRESH = "FreshMarker"


class Screen:
    """Small fixed-size terminal emulator for the chat CUP row painter."""

    def __init__(self, raw, cols=80, rows=24):
        self.cols, self.rows = cols, rows
        self.grid = [[" "] * cols for _ in range(rows)]
        self.r = self.c = 0
        self.wrap = False
        text = raw.decode("utf-8", "replace")
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                i = self._escape(text, i)
            elif ch == "\r":
                self.c = 0
                self.wrap = False
                i += 1
            elif ch == "\n":
                self._next_row()
                i += 1
            elif ch == "\b":
                self.c = max(0, self.c - 1)
                self.wrap = False
                i += 1
            elif ord(ch) < 32 or ch == "\x7f":
                i += 1
            else:
                if self.wrap:
                    self.c = 0
                    self._next_row()
                    self.wrap = False
                self.grid[self.r][self.c] = ch
                if self.c + 1 < self.cols:
                    self.c += 1
                else:
                    self.wrap = True
                i += 1

    def _next_row(self):
        self.r += 1
        if self.r >= self.rows:
            self.grid.pop(0)
            self.grid.append([" "] * self.cols)
            self.r = self.rows - 1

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
            params, final = text[i + 2:j], text[j]
            self.wrap = False
            if final in "Hf":
                parts = params.split(";")
                row = int(parts[0]) if parts[0] else 1
                col = int(parts[1]) if len(parts) > 1 and parts[1] else 1
                self.r = min(max(row - 1, 0), self.rows - 1)
                self.c = min(max(col - 1, 0), self.cols - 1)
            elif final == "J" and params in ("2", "3"):
                self.grid = [[" "] * self.cols for _ in range(self.rows)]
                self.r = self.c = 0
            elif final == "K":
                if params == "2":
                    self.grid[self.r] = [" "] * self.cols
                elif params in ("", "0"):
                    self.grid[self.r][self.c:] = [" "] * (self.cols - self.c)
            return j + 1
        if kind == "]":
            j = i + 2
            while j < n:
                if text[j] == "\x07":
                    return j + 1
                if text[j] == "\x1b" and j + 1 < n and text[j + 1] == "\\":
                    return j + 2
                j += 1
            return n
        return min(i + 2, n)

    @property
    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.grid)


def frame(chat):
    return Screen(chat.raw).text


def settle(chat, seconds=0.12):
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        chat.read(min(0.03, left))


def wait_screen(chat, predicate, label, timeout=8):
    deadline = time.monotonic() + timeout
    while True:
        chat.read(0.03)
        view = frame(chat)
        if predicate(view):
            return view
        if time.monotonic() >= deadline:
            raise AssertionError((label, view))


def composer_text(view):
    lines = view.split("\n")
    rules = [
        i for i, line in enumerate(lines)
        if line.strip() and set(line.strip()) == {"─"}
    ]
    if len(rules) < 2:
        return None
    rows = []
    for line in lines[rules[-2] + 1:rules[-1]]:
        item = line.rstrip()
        if item.startswith("❯"):
            rows.append(item[2:] if item.startswith("❯ ") else item[1:])
    return "\n".join(rows) if rows else None


def wait_composer(chat, expected, label, timeout=8):
    deadline = time.monotonic() + timeout
    # A saturated Up/Down is a no-op on the frame; give the key time to be
    # consumed and prove the composer did not change afterwards.
    if composer_text(frame(chat)) == expected:
        settle(chat, 0.15)
    while True:
        chat.read(0.03)
        got = composer_text(frame(chat))
        if got == expected:
            break
        if time.monotonic() >= deadline:
            raise AssertionError((label, expected, got, frame(chat)))
    settle(chat, 0.06)
    final = composer_text(frame(chat))
    assert final == expected, (label, "recall settled wrongly", expected, final)


def ask(gpt, db, prompt, reply, *options):
    gpt.turns.append(reply)
    before = len(gpt.requests)
    result = gpt.run("ask", "--session-db", str(db), *options, prompt)
    assert result.returncode == 0 and result.stderr == b"", (
        prompt, result.returncode, result.stderr
    )
    assert result.stdout == (reply + "\n\n").encode(), (prompt, result.stdout)
    assert len(gpt.requests) == before + 1, (prompt, len(gpt.requests))


def show(gpt, db, selector):
    result = gpt.run("--session-db", str(db), "sessions", "show", "--json", selector)
    assert result.returncode == 0 and result.stderr == b"", (
        selector, result.returncode, result.stderr
    )
    return json.loads(result.stdout.decode("utf-8"))


def rows(gpt, db):
    result = gpt.run("--session-db", str(db), "sessions", "list")
    assert result.returncode == 0 and result.stderr == b"", (
        "list", result.returncode, result.stderr
    )
    return [
        (int(number), session_id)
        for number, session_id in SESSION_ROW.findall(result.stdout.decode("utf-8"))
    ]


def user_texts(detail):
    return [
        message["text_content"]
        for message in detail["messages"]
        if message["role"] == "user"
    ]


def request_user_texts(body):
    items = body.get("input")
    if items is None:
        items = body.get("messages") or []
    texts = []
    for item in items:
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        content = item.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict)
            )
        texts.append(content)
    return texts


def new_chat(gpt, db, *args, **kwargs):
    return Chat(
        args=("--session-db", str(db), *args),
        turns=[],
        gap=0,
        env={"TERM_LLM_CONFIG": str(gpt.config)},
        **kwargs,
    )


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    sys.argv[1] = str(binary)
    with GPT() as gpt:
        gpt.turns.clear()
        db = gpt.root / "history-switch.db"
        # Alpha (#1) has three completed prompts; beta (#2) has two.
        ask(gpt, db, ALPHA[0], ALPHA_REPLIES[0])
        ask(gpt, db, ALPHA[1], ALPHA_REPLIES[1], "-r=#1")
        ask(gpt, db, ALPHA[2], ALPHA_REPLIES[2], "-r=#1")
        ask(gpt, db, BETA[0], BETA_REPLIES[0])
        ask(gpt, db, BETA[1], BETA_REPLIES[1], "-r=#2")
        assert len(gpt.requests) == 5, gpt.requests
        seeded = rows(gpt, db)
        assert [number for number, _ in seeded] == [2, 1], seeded
        alpha_start = show(gpt, db, "#1")
        beta_start = show(gpt, db, "#2")
        assert user_texts(alpha_start) == ALPHA, user_texts(alpha_start)
        assert user_texts(beta_start) == BETA, user_texts(beta_start)

        # 1. Startup resume seeds alpha only; draft/cursor restore; a miss
        #    imports nothing; /new clears recall.
        with new_chat(gpt, db, "--resume=#1") as chat:
            wait_screen(
                chat,
                lambda view: (
                    ALPHA_REPLIES[2] in view and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "alpha resume painted",
            )
            assert BETA[0] not in chat.text and BETA[1] not in chat.text

            chat.send(UP)
            wait_composer(chat, ALPHA[2], "alpha newest recalled")
            chat.send(UP)
            wait_composer(chat, ALPHA[1], "alpha second recalled")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "alpha oldest recalled")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "alpha oldest clamped")
            chat.send(DOWN)
            wait_composer(chat, ALPHA[1], "down to newer seed")
            chat.send(DOWN)
            wait_composer(chat, ALPHA[2], "down to newest seed")
            chat.send(DOWN)
            wait_composer(chat, HINT, "down restores empty draft")

            chat.send(DRAFT)
            wait_composer(chat, DRAFT, "draft typed")
            chat.send(LEFT * 3)
            settle(chat, 0.15)
            chat.send(UP)
            wait_composer(chat, ALPHA[2], "draft saved before newest recall")
            chat.send(UP)
            wait_composer(chat, ALPHA[1], "older recall while draft saved")
            chat.send(DOWN)
            wait_composer(chat, ALPHA[2], "down to newest before restore")
            chat.send(DOWN)
            wait_composer(chat, DRAFT, "draft text restored")
            chat.send("Z")
            wait_composer(chat, EDITED_DRAFT, "draft cursor restored at caret")
            gpt.turns.append("DraftRestoreReply")
            chat.send(ENTER)
            wait_screen(
                chat,
                lambda view: (
                    "DraftRestoreReply" in view and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "draft restore submitted",
            )
            assert len(gpt.requests) == 6, gpt.requests
            body = gpt.requests[-1]
            assert request_user_texts(body) == ALPHA + [EDITED_DRAFT], (
                request_user_texts(body)
            )
            wire = json.dumps(body, ensure_ascii=False)
            for forbidden in BETA + BETA_REPLIES:
                assert forbidden not in wire, forbidden

            chat.send("/resume no-such-session-xyz\r")
            wait_screen(chat, lambda view: "session not found" in view,
                        "missing resume notice")
            assert len(gpt.requests) == 6
            assert ALPHA_REPLIES[2] in frame(chat), "miss changed active history"
            chat.send(UP)
            wait_composer(chat, "/resume no-such-session-xyz",
                          "command recall after miss")
            chat.send(UP)
            wait_composer(chat, EDITED_DRAFT, "draft recall after miss")
            chat.send(UP)
            wait_composer(chat, ALPHA[2], "alpha seed after miss")
            chat.send(UP)
            wait_composer(chat, ALPHA[1], "alpha seed order after miss")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "alpha oldest after miss")
            for _ in range(3):
                chat.send(UP)
                wait_composer(chat, ALPHA[0], "miss imported no foreign prompts")

            chat.send(ESC)
            wait_composer(chat, HINT, "cleared recalled line")
            chat.send("/new\r")
            wait_screen(chat, lambda view: "No messages yet." in view and view.rstrip().endswith("gpt-6.2-sol-medium"),
                        "new command")
            chat.send(UP)
            wait_composer(chat, HINT, "new cleared recall")
            chat.send(FRESH)
            wait_composer(chat, FRESH, "fresh draft after new")
            gpt.turns.append("FreshMarkerReply")
            chat.send(ENTER)
            wait_screen(
                chat,
                lambda view: (
                    "FreshMarkerReply" in view and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "fresh prompt submitted",
            )
            assert len(gpt.requests) == 7, gpt.requests
            assert request_user_texts(gpt.requests[-1]) == [FRESH], (
                request_user_texts(gpt.requests[-1])
            )
            assert chat.quit() == 0, chat.text[-900:]

        assert len(gpt.requests) == 7
        assert user_texts(show(gpt, db, "#1")) == ALPHA + [EDITED_DRAFT]
        assert show(gpt, db, "#2") == beta_start
        assert user_texts(show(gpt, db, "#3")) == [FRESH]
        alpha_before = show(gpt, db, "#1")
        beta_before = show(gpt, db, "#2")
        fresh_before = show(gpt, db, "#3")

        # 2. Preview, switching, branching and browser switching keep recall
        #    scoped to the chosen view.
        with new_chat(gpt, db, "--resume=#2") as chat:
            wait_screen(
                chat,
                lambda view: (
                    BETA_REPLIES[1] in view and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "beta resume painted",
            )

            order = [number for number, _ in rows(gpt, db)]
            chat.send("/resume\r")
            wait_screen(
                chat,
                lambda view: "Saved sessions" in view and "> #2" in view,
                "saved list opened at beta",
            )
            delta = order.index(1) - order.index(2)
            for _ in range(abs(delta)):
                chat.send("j" if delta > 0 else "k")
            wait_screen(
                chat,
                lambda view: "Saved sessions" in view and "> #1" in view,
                "alpha row selected",
            )
            chat.send("i")
            wait_screen(
                chat,
                lambda view: (
                    "Session preview #1" in view
                    and ALPHA[0] in view
                    and BETA[0] not in view
                ),
                "alpha preview shown",
            )
            assert len(gpt.requests) == 7
            chat.send(ESC)
            wait_screen(
                chat,
                lambda view: "Saved sessions" in view and "> #1" in view,
                "back to saved list",
            )
            chat.send("q")
            wait_screen(
                chat,
                lambda view: (
                    composer_text(view) == HINT and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "chat restored after preview",
            )
            assert len(gpt.requests) == 7
            chat.send(UP)
            wait_composer(chat, "/resume", "current-launch command recall")
            chat.send(UP)
            wait_composer(chat, BETA[1], "preview did not import alpha newest")
            chat.send(UP)
            wait_composer(chat, BETA[0], "preview did not import alpha older")
            chat.send(UP)
            wait_composer(chat, BETA[0], "preview imported no extra prompts")
            chat.send(DOWN)
            wait_composer(chat, BETA[1], "down after preview recall")
            chat.send(DOWN)
            wait_composer(chat, "/resume", "down to command recall")
            chat.send(DOWN)
            wait_composer(chat, HINT, "down restores pre-preview draft")

            chat.send("/resume #1\r")
            wait_screen(chat, lambda view: "Resumed session #1" in view,
                        "switched to alpha")
            assert len(gpt.requests) == 7
            chat.send(UP)
            wait_composer(chat, EDITED_DRAFT, "alpha newest seed after switch")
            chat.send(UP)
            wait_composer(chat, ALPHA[2], "alpha third turn seeded")
            chat.send(UP)
            wait_composer(chat, ALPHA[1], "alpha second turn seeded")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "alpha first turn seeded")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "switch dropped beta prompts")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "switch replaced the old view")

            chat.send(ESC)
            wait_composer(chat, HINT, "cleared before tree")
            chat.send("/tree\r")
            wait_screen(
                chat,
                lambda view: "Branch #1" in view and "> Turn 4" in view,
                "tree opened at last turn",
            )
            assert len(gpt.requests) == 7
            chat.send("k")
            wait_screen(
                chat,
                lambda view: "Branch #1" in view and "> Turn 3" in view,
                "tree moved to turn 3",
            )
            chat.send(ENTER)
            wait_screen(chat, lambda view: "Branched through turn 3" in view,
                        "branch created")
            assert len(gpt.requests) == 7
            chat.send(UP)
            wait_composer(chat, ALPHA[2], "branch seeds prefix newest")
            chat.send(UP)
            wait_composer(chat, ALPHA[1], "branch seeds prefix middle")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "branch seeds prefix oldest")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "branch excluded turn four")
            chat.send(UP)
            wait_composer(chat, ALPHA[0], "branch excluded foreign prompts")
            gpt.turns.append("BranchFollowReply")
            chat.send(ENTER)
            wait_screen(
                chat,
                lambda view: (
                    "BranchFollowReply" in view and view.rstrip().endswith("gpt-6.2-sol-medium")
                ),
                "branch follow-up submitted",
            )
            assert len(gpt.requests) == 8, gpt.requests
            body = gpt.requests[-1]
            assert request_user_texts(body) == [
                ALPHA[0], ALPHA[1], ALPHA[2], ALPHA[0]
            ], request_user_texts(body)
            wire = json.dumps(body, ensure_ascii=False)
            assert EDITED_DRAFT not in wire
            for forbidden in BETA + BETA_REPLIES:
                assert forbidden not in wire, forbidden

            order = [number for number, _ in rows(gpt, db)]
            chat.send("/resume\r")
            wait_screen(
                chat,
                lambda view: "Saved sessions" in view and "> #4" in view,
                "browser opened at branch",
            )
            delta = order.index(2) - order.index(4)
            for _ in range(abs(delta)):
                chat.send("j" if delta > 0 else "k")
            wait_screen(
                chat,
                lambda view: "Saved sessions" in view and "> #2" in view,
                "beta row selected in browser",
            )
            assert len(gpt.requests) == 8
            chat.send(ENTER)
            wait_screen(chat, lambda view: "Resumed session #2" in view,
                        "browser switched to beta")
            assert len(gpt.requests) == 8
            chat.send(UP)
            wait_composer(chat, BETA[1], "browser switch seeds beta newest")
            chat.send(UP)
            wait_composer(chat, BETA[0], "browser switch seeds beta oldest")
            chat.send(UP)
            wait_composer(chat, BETA[0], "browser switch dropped branch seed")
            chat.send(UP)
            wait_composer(chat, BETA[0], "browser switch dropped foreign seeds")
            chat.send(ESC)
            wait_composer(chat, HINT, "cleared before quit")
            assert chat.quit() == 0, chat.text[-900:]

        assert len(gpt.requests) == 8, gpt.requests
        assert len(gpt.turns) == 8, gpt.turns
        assert show(gpt, db, "#1") == alpha_before, "source alpha changed"
        assert show(gpt, db, "#2") == beta_before, "beta changed without a turn"
        assert show(gpt, db, "#3") == fresh_before, "fresh session changed"
        branch = show(gpt, db, "#4")
        assert branch["session"]["number"] == 4, branch["session"]
        assert branch["session"]["id"] != alpha_before["session"]["id"]
        assert user_texts(branch) == [
            ALPHA[0], ALPHA[1], ALPHA[2], ALPHA[0]
        ], user_texts(branch)
        assert sorted(number for number, _ in rows(gpt, db)) == [1, 2, 3, 4]

    print("OK: recall follows resume/switch/branch views, preview and misses import "
          "nothing, Down restores draft cursor, /new clears recall")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
