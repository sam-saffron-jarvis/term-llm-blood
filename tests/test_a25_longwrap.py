"""A normal draft wraps at word boundaries and reflows when widened."""

from footer25_fixture import Footer


ROWS = 16
NARROW = 34
WIDE = 120
DRAFT = (
    "amber birch cedar dogwood elm fir hazel juniper larch maple "
    "oak pine poplar spruce willow"
)


def composer_rows(view, cols):
    rule = "─" * cols
    if view.lines[ROWS - 2 : ROWS - 1] != [rule]:
        return []
    start = ROWS - 3
    while start >= 0 and view.lines[start] != rule:
        start -= 1
    return view.lines[start + 1 : ROWS - 2] if start >= 0 else []


def test_longwrap():
    y = ROWS - 3
    with Footer(cols=NARROW, rows=ROWS) as f:
        idle = f.wait(
            lambda v: (
                composer_rows(v, NARROW) == ["❯ Type a message..."]
                and "qwen3.5:9b" in v.status
            )
        )
        status = idle.status
        f.send(DRAFT)
        wrapped = f.wait(
            lambda v: (
                v.visible
                and v.y == y
                and v.lines[y].endswith(" willow")
                and v.x == len(v.lines[y])
            )
        )
        lines = composer_rows(wrapped, NARROW)
        assert len(lines) >= 3, lines
        words = [word for line in lines for word in line.removeprefix("❯ ").split()]
        assert words == DRAFT.split(), lines
        assert wrapped.lines[ROWS - 1] == status

        # Reflow with the caret inside the final word, not just at draft end.
        f.send("\x1b[D" * 3)
        f.wait(lambda v: v.visible and (v.x, v.y) == (len(lines[-1]) - 3, y))
        f.resize(WIDE, rows=ROWS)
        wide = f.wait(
            lambda v: (
                composer_rows(v, WIDE) == ["❯ " + DRAFT]
                and v.visible
                and (v.x, v.y) == (2 + len(DRAFT) - 3, y)
            )
        )
        assert wide.lines[ROWS - 1] == status


if __name__ == "__main__":
    test_longwrap()
