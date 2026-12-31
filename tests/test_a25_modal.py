"""A modal hides the terminal cursor and returns it to the intact draft."""

from footer25_fixture import Footer


def main():
    rows = 16
    draft = "how man"
    with Footer(rows=rows) as f:
        y = rows - 3
        f.wait(lambda v: v.lines[y] == "❯ Type a message..." and v.visible)
        f.send(draft)
        f.wait(
            lambda v: v.lines[y] == f"❯ {draft}" and v.visible and (v.x, v.y) == (9, y)
        )
        # Use a mid-draft cursor so a reset to the end cannot pass.
        f.send("\x02")  # Ctrl+B

        def draft_at_cursor(v):
            return v.lines[y] == f"❯ {draft}" and v.visible and (v.x, v.y) == (8, y)

        f.wait(draft_at_cursor)
        for key, title in (("\x0f", "Inspector"), ("\x08", "Help")):
            f.send(key)
            f.wait(lambda v: v.lines[0] == title and not v.visible)
            # A printable key belongs to the modal, not the composer.
            f.send("Z\x1b")
            f.wait(draft_at_cursor)

        f.send("y")
        f.wait(
            lambda v: v.lines[y] == "❯ how mayn" and v.visible and (v.x, v.y) == (9, y)
        )


if __name__ == "__main__":
    main()
