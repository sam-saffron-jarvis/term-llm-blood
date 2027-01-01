#!/usr/bin/env python3
"""Exercise image edits: python3 -B tests/image/test_image_edit.py ./blood-cli."""

import base64

from image_driver import GIF, PNG, Image


PROMPT = 'Make the square "blue".'
EDIT_PATH = "/fixture/chatgpt/images/edits"
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def assert_edit(h, result, *, size="auto", quality="auto", background="auto"):
    assert result.returncode == 0, result.stderr
    assert result.stdout == PNG, "raw stdout must contain only the edited PNG"
    assert h.paths == [EDIT_PATH], h.paths
    (post,) = h.posts
    assert post["prompt"] == PROMPT, post["prompt"]
    assert post["size"] == size, post["size"]
    assert post["quality"] == quality, post["quality"]
    assert post["background"] == background, post["background"]
    (image,) = post["images"]
    assert image["image_url"] == PNG_URL, "edit must send the original PNG as a data URL"


def assert_rejected(h, *args, stdin=b""):
    result = h.run(*args, "-o", "-", stdin=stdin)
    assert result.returncode > 0, (args, result.returncode, result.stderr)
    assert not result.stdout, (args, result.stdout[:80])
    assert result.stderr.strip(), (args, "missing error diagnostic")
    assert not h.paths and not h.posts, (args, h.paths)


with Image() as h:
    (h.root / "source image.png").write_bytes(PNG)
    result = h.run(
        "-i", "source image.png", "--size", "2K", PROMPT,
        "--aspect-ratio", "16:9", "--quality", "high", "--background", "opaque", "-o", "-",
    )
    assert_edit(h, result, size="2560x1440", quality="high", background="opaque")

with Image() as h:
    assert_edit(h, h.run(PROMPT, "-i", "-", "-o", "-", stdin=PNG))

# Both images are valid; the rejection must be due to the input count.
with Image() as h:
    (h.root / "first.png").write_bytes(PNG)
    (h.root / "second.png").write_bytes(PNG)
    assert_rejected(h, PROMPT, "-i", "first.png", "--input", "second.png")

with Image() as h:
    (h.root / "first.png").write_bytes(PNG)
    assert_rejected(h, PROMPT, "-i", "first.png", "-i", "-", stdin=PNG)

# An extension or PNG signature alone must not make invalid data uploadable.
for data in (b"not an image", PNG[:8], GIF):
    with Image() as h:
        (h.root / "invalid.png").write_bytes(data)
        assert_rejected(h, PROMPT, "-i", "invalid.png")

with Image() as h:
    assert_rejected(h, PROMPT, "-i", "missing.png")

with Image() as h:
    path = h.root / "oversized.png"
    path.write_bytes(PNG)
    with path.open("r+b") as file:
        file.truncate(20 * 1024 * 1024 + 1)
    assert_rejected(h, PROMPT, "-i", path.name)

for data in (b"", b"not an image"):
    with Image() as h:
        assert_rejected(h, PROMPT, "-i", "-", stdin=data)

with Image() as h:
    assert_rejected(h, "-i", "-", stdin=PNG)
