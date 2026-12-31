from footer25_fixture import Footer

ROWS = 16
MODEL = "qwen3.5:9b"
PLACEHOLDER = "❯ Type a message..."


def check_frame(view, cols, x):
    # Exact footer rows catch wrapped separators, a missing last column,
    # and any legacy turn counter or shortcut hints in the status line.
    assert view.lines[-4] == "─" * cols, view.lines
    assert view.lines[-2] == "─" * cols, view.lines
    assert view.lines[-1] == view.status == MODEL, view.lines
    assert (view.x, view.y, view.visible) == (x, ROWS - 3, True), view.lines


def check_width(cols):
    with Footer(
        cols=cols, rows=ROWS, args=("--tools", "none"), model=MODEL, color=False
    ) as f:
        idle = f.wait(
            lambda v: v.visible and v.lines[-3].startswith("❯ Type a message")
        )
        check_frame(idle, cols, 2)
        hint = idle.lines[-3]
        if cols >= len(PLACEHOLDER):
            assert hint == PLACEHOLDER, hint
        else:
            assert len(hint) <= cols, hint

        f.send("how man")
        edited = f.wait(lambda v: v.visible and v.lines[-3] == "❯ how man")
        check_frame(edited, cols, 9)

        # Move into the existing text without changing the rendered line.
        f.send("\x1b[D")
        moved = f.wait(lambda v: v.visible and v.x == 8)
        assert moved.lines[-3] == "❯ how man", moved.lines
        check_frame(moved, cols, 8)
        assert not f.requests, f.requests


if __name__ == "__main__":
    for width in (78, 34, 18):
        check_width(width)
    print("OK: plain no-tools footer and live cursor at widths 78, 34, 18")
