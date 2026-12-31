"""Bracketed paste stays in the composer during vertical cursor movement."""

from footer25_fixture import Footer


def main():
    draft = ("red apple", "green fig", "ripe pear")
    with Footer() as f:
        idle = f.wait(
            lambda v: (
                v.visible
                and "qwen3.5:9b" in v.status
                and "Type a message..." in v.lines[v.y]
            )
        )
        f.send("\x1b[200~" + "\n".join(draft) + "\x1b[201~")

        def has_draft(v):
            return v.y >= 2 and all(
                v.lines[v.y - 2 + i].endswith(text) for i, text in enumerate(draft)
            )

        pasted = f.wait(lambda v: v.visible and has_draft(v))
        top = pasted.y - 2
        rows = pasted.lines[top : top + len(draft)]

        def check(v, index):
            assert v.status == idle.status, (idle.status, v.status)
            assert v.lines[top : top + len(draft)] == rows, v.lines
            assert v.x == len(rows[index]), (v.x, v.y, rows[index])

        check(pasted, 2)
        for key, index in (("\x1b[A", 1), ("\x1b[A", 0), ("\x1b[B", 1), ("\x1b[B", 2)):
            f.send(key)
            moved = f.wait(lambda v: v.visible and v.y == top + index)
            check(moved, index)

        assert not f.requests, f.requests


if __name__ == "__main__":
    main()
