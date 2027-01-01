#!/usr/bin/env python3
"""Run with python3 -B tests/ask/test_images_invalid.py /absolute/path/to/term-llm."""

import base64
import os
from pathlib import Path
import struct
import sys
import zlib

from ask_images_fixture import fixture


SIGNATURE = b"\x89PNG\r\n\x1a\n"
CANARY = b"synthetic-a39-invalid-image-content"
INVALID = b"invalid or unsupported PNG"


def chunk(kind, data=b""):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data)))


def image(width=1, *, bad_header=False, cut_idat=False, bad_crc=False):
    # A single filter-0 RGB row. The oversized-width case contains the full
    # row and valid CRCs and is far smaller than any raw-byte limit.
    header = struct.pack(">IIBBBBB", width, 1, 3 if bad_header else 8, 2, 0, 0, 0)
    compressed = zlib.compress(b"\x00" + b"\x37\x59\x8b" * width)
    # Retain just the zlib header and rebuild the chunk with a matching CRC:
    # lengths, critical CRCs and IEND are intact, but no scanline can decode.
    idat = chunk(b"IDAT", compressed[:2] if cut_idat else compressed)
    if bad_crc:
        idat = idat[:-1] + bytes([idat[-1] ^ 1])
    return (SIGNATURE + chunk(b"IHDR", header)
            + chunk(b"tEXt", b"Comment\x00" + CANARY) + idat + chunk(b"IEND"))


def assert_refused(case, label, result, diagnostic, raw=b"", path=None):
    assert result.returncode > 0, f"{label}: expected a controlled CLI error"
    assert not case.attempts, f"{label}: contacted the provider before rejecting input"
    assert not result.stdout, f"{label}: wrote unexpected stdout on rejection"
    assert diagnostic in result.stderr, f"{label}: missing expected input diagnostic"
    output = result.stderr
    assert CANARY not in output and b"iVBORw0KGgo" not in output, f"{label}: leaked image data"
    if raw:
        assert raw not in output and base64.b64encode(raw) not in output, f"{label}: leaked input"
    if path is not None:
        assert os.fsencode(path.name) not in output, f"{label}: leaked attachment path"


def check_path(binary, kind, diagnostic):
    with fixture(binary) as case:
        path = case.root / "synthetic-a39-private-source.png"
        if kind == "directory":
            path.mkdir()
        elif kind == "FIFO":
            # No writer: a blocking open will fail the fixture's child timeout.
            os.mkfifo(path, mode=0o600)
        assert_refused(case, kind, case.ask("-f", str(path)), diagnostic, path=path)


def check_image(binary, label, raw, *, as_stdin=False, ranged=False):
    with fixture(binary) as case:
        if as_stdin:
            assert_refused(case, label, case.ask(stdin=raw), INVALID, raw)
            return
        path = case.root / "synthetic-a39-private-image.png"
        path.write_bytes(raw)
        spec = str(path) + (":1-1" if ranged else "")
        diagnostic = b"ask PNG attachments do not support line ranges" if ranged else INVALID
        assert_refused(case, label, case.ask("-f", spec), diagnostic, raw, path)


def check(binary):
    for kind, diagnostic in (
        ("missing file", b"failed to open ask attachment file"),
        ("directory", b"expected regular files"),
        ("FIFO", b"expected regular files"),
    ):
        check_path(binary, kind, diagnostic)

    valid = image()
    check_image(binary, "ranged valid PNG", valid, ranged=True)
    corrupt_crc = image(bad_crc=True)
    for label, raw in (
        ("truncated IEND", valid[:-1]),
        ("truncated IDAT stream", image(cut_idat=True)),
        ("invalid critical IDAT CRC", corrupt_crc),
        ("PNG signature with illegal IHDR bit depth", image(bad_header=True)),
        ("over-axis PNG with small encoded size", image(width=8193)),
    ):
        assert len(raw) < 1024, f"{label}: fixture must not exercise a raw-byte limit"
        check_image(binary, label, raw)
    check_image(binary, "corrupt PNG stdin", corrupt_crc, as_stdin=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: invalid ask attachments are rejected without contacting the provider")
