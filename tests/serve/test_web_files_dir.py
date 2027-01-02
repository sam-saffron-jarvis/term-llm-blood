#!/usr/bin/env python3
"""--files-dir and /files/: auth, content types, ranges, and no escape by .. or symlink."""

import os
from pathlib import Path
import sys
import tempfile

from web_fixture import Web

PASSIVE_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
    "img-src data:; base-uri 'none'; form-action 'none'"
)


def main():
    binary = sys.argv[1]

    # 1. Without --files-dir, /files/ returns 404.
    with Web(binary) as w:
        assert w.get("/ui/files/video.mp4")[0] == 404

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        outside = root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"OUTSIDE SECRET")
        (root / "secret.txt").write_bytes(b"PARENT SECRET")

        fdir = root / "files"
        (fdir / "nested").mkdir(parents=True)
        (fdir / "clip.mp4").write_bytes(b"0123456789")
        (fdir / "doc.pdf").write_bytes(b"%PDF-1.7 demo")
        (fdir / "index.html").write_bytes(b"<html>root-index</html>")
        (fdir / "nested" / "index.html").write_bytes(b"<html>nested-index</html>")
        (fdir / "inside.txt").write_bytes(b"inside ok")
        (fdir / "magic_png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        (fdir / "raw_bin").write_bytes(b"\x00\x01\x02\x03")
        os.symlink(fdir / "inside.txt", fdir / "link-in.txt")
        os.symlink(outside / "secret.txt", fdir / "link-out.txt")
        os.symlink(outside, fdir / "link-dir")

        token = "s+ec/ret=1"
        auth = {"Authorization": f"Bearer {token}"}

        # 2. Auth, content types, CSP, HEAD, ranges, and traversal/symlink rejection.
        with Web(binary, "--token", token, "--files-dir", str(fdir), auth=True) as w:
            # Unauthorized denied (no bytes leaked).
            for hdrs, label in (
                ({}, "no auth"),
                ({"Authorization": "Bearer wrong"}, "wrong bearer"),
                ({"Cookie": "term_llm_token=wrong"}, "wrong cookie"),
                ({"x-api-key": "wrong"}, "wrong api key"),
            ):
                st, _, body = w.get("/ui/files/inside.txt", headers=hdrs)
                assert st == 401 and b"inside ok" not in body, (label, st, body)

            # Cookie auth works on GET/HEAD (with percent-encoding) and NOT on POST.
            st, _, body = w.get("/ui/files/inside.txt", headers={"Cookie": "foo=1; term_llm_token=s%2Bec%2Fret%3D1"})
            assert st == 200 and body == b"inside ok", (st, body)
            st, _, _ = w.request("POST", "/ui/files/inside.txt", b"", {"Cookie": "term_llm_token=s%2Bec%2Fret%3D1"})
            assert st == 401, st
            st, _, body = w.get("/ui/files/inside.txt", headers={"x-api-key": token})
            assert st == 200 and body == b"inside ok", (st, body)

            # Content types, passive sandbox CSP, Cache-Control, Accept-Ranges, no index.html redirect.
            st, hdrs, body = w.get("/ui/files/clip.mp4", headers=auth)
            assert st == 200 and body == b"0123456789", (st, body)
            assert hdrs["content-type"] == "video/mp4", hdrs
            assert hdrs["accept-ranges"] == "bytes", hdrs
            assert hdrs["content-security-policy"] == PASSIVE_CSP, hdrs
            assert hdrs["x-content-type-options"] == "nosniff", hdrs
            assert hdrs["cache-control"] == "private, max-age=86400", hdrs
            assert hdrs["vary"] == "Authorization, Cookie", hdrs

            st, hdrs, body = w.get("/ui/files/doc.pdf", headers=auth)
            assert st == 200 and hdrs["content-type"] == "application/pdf" and body.startswith(b"%PDF-")

            for p, expected_body in (
                ("/ui/files/index.html", b"<html>root-index</html>"),
                ("/ui/files/nested/index.html", b"<html>nested-index</html>"),
            ):
                st, hdrs, body = w.get(p, headers=auth)
                assert st == 200 and hdrs["content-type"] == "text/html; charset=utf-8" and body == expected_body, (p, st, hdrs, body)

            # Sniffed content types for extensionless files.
            st, hdrs, _ = w.get("/ui/files/magic_png", headers=auth)
            assert st == 200 and hdrs["content-type"] == "image/png", (st, hdrs)
            st, hdrs, _ = w.get("/ui/files/raw_bin", headers=auth)
            assert st == 200 and hdrs["content-type"] == "application/octet-stream", (st, hdrs)

            # HEAD returns full Content-Length and empty body.
            st, hdrs, body = w.request("HEAD", "/ui/files/clip.mp4", headers=auth)
            assert st == 200 and body == b"" and hdrs["content-length"] == "10", (st, hdrs, body)

            # Byte ranges (206 Partial Content and 416 Range Not Satisfiable).
            st, hdrs, body = w.get("/ui/files/clip.mp4", headers={**auth, "Range": "bytes=2-5"})
            assert st == 206 and body == b"2345" and hdrs["content-range"] == "bytes 2-5/10", (st, hdrs, body)

            st, hdrs, body = w.get("/ui/files/clip.mp4", headers={**auth, "Range": "bytes=6-"})
            assert st == 206 and body == b"6789" and hdrs["content-range"] == "bytes 6-9/10", (st, hdrs, body)

            st, hdrs, body = w.get("/ui/files/clip.mp4", headers={**auth, "Range": "bytes=-4"})
            assert st == 206 and body == b"6789" and hdrs["content-range"] == "bytes 6-9/10", (st, hdrs, body)

            # A player's open-ended request on a long video gets a first part, not an error.
            size = (64 << 20) + 5
            with (fdir / "long.mp4").open("wb") as f:
                f.truncate(size)
            st, hdrs, body = w.get("/ui/files/long.mp4", headers={**auth, "Range": "bytes=0-"})
            assert st == 206 and len(body) == 64 << 20, (st, len(body))
            assert hdrs["content-range"] == f"bytes 0-{(64 << 20) - 1}/{size}", hdrs
            st, hdrs, body = w.get("/ui/files/long.mp4", headers={**auth, "Range": f"bytes={64 << 20}-"})
            assert st == 206 and len(body) == 5, (st, len(body))

            st, hdrs, _ = w.get("/ui/files/clip.mp4", headers={**auth, "Range": "bytes=100-200"})
            assert st == 416 and hdrs["content-range"] == "bytes */10", (st, hdrs)

            # Symlink inside files-dir is allowed; escapes by .. or symlink are 404.
            st, _, body = w.get("/ui/files/link-in.txt", headers=auth)
            assert st == 200 and body == b"inside ok", (st, body)

            for blocked in (
                "/ui/files/",
                "/ui/files/nested",
                "/ui/files/missing.txt",
                "/ui/files/../secret.txt",
                "/ui/files/..%2Fsecret.txt",
                "/ui/files/%2e%2e/secret.txt",
                "/ui/files/nested/../../secret.txt",
                "/ui/files/link-out.txt",
                "/ui/files/link-dir/secret.txt",
            ):
                st, _, body = w.get(blocked, headers=auth)
                assert st == 404 and b"SECRET" not in body, (blocked, st, body)

            # Non-GET/HEAD -> 405 with Allow: GET, HEAD.
            st, hdrs, _ = w.request("POST", "/ui/files/clip.mp4", b"", auth)
            assert st == 405 and hdrs.get("allow") == "GET, HEAD", (st, hdrs)

        # 3. serve.files_dir in config.yaml works without --files-dir flag.
        w = Web(binary)
        cfg_file = w.home / ".config/term-llm/config.yaml"
        cfg_file.write_text(cfg_file.read_text() + f"serve: {{files_dir: '{fdir}'}}\n")
        with w:
            st, _, body = w.get("/ui/files/inside.txt")
            assert st == 200 and body == b"inside ok", (st, body)

    print("OK: --files-dir and /files/ match Go behavior")


if __name__ == "__main__":
    main()
