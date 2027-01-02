#!/usr/bin/env python3
"""/images/ and /media/ for saved session media: auth, allowlists, ranges, downloads, HTML preview/zip, and symlink rejection."""

import io
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse
import zipfile

from web_fixture import Web

PASSIVE_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
    "img-src data:; base-uri 'none'; form-action 'none'"
)
INTERACTIVE_HTML_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data:; media-src data:; font-src data:; "
    "connect-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


def main():
    binary = sys.argv[1]

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        outside = root / "outside"
        outside.mkdir()
        (outside / "secret.png").write_bytes(b"OUTSIDE-IMAGE-SECRET")
        (outside / "secret.mp4").write_bytes(b"OUTSIDE-MEDIA-SECRET")

        img_dir = root / "custom-images"
        (img_dir / "nested").mkdir(parents=True)
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"0123456789ABCDEF"
        (img_dir / "photo.png").write_bytes(png_bytes)
        (img_dir / "nested" / "shot.jpg").write_bytes(b"\xff\xd8\xff\xe0JPEGDATA")
        (img_dir / "active.html").write_bytes(b"<!doctype html><script>alert(1)</script>")
        os.symlink(img_dir / "photo.png", img_dir / "link-in.png")
        os.symlink(outside / "secret.png", img_dir / "link-out.png")
        os.symlink(outside, img_dir / "link-dir")

        token = "m+ed/ia=9"
        auth = {"Authorization": f"Bearer {token}"}

        # 1. /images/ with configured image.output_dir and /media/ under XDG_DATA_HOME/term-llm/media
        w = Web(binary, "--token", token, auth=True)
        w.env["XDG_DATA_HOME"] = str(w.home / ".local" / "share")
        cfg_path = Path(w.env["TERM_LLM_CONFIG"])
        cfg_path.write_text(cfg_path.read_text() + f"\nimage:\n  output_dir: {img_dir}\n")
        with w:
            media_dir = Path(w.env["XDG_DATA_HOME"]) / "term-llm" / "media"
            (media_dir / "nested").mkdir(parents=True)

            h_html = "a" * 32 + ".html"
            h_txt = "b" * 32 + ".txt"
            h_md = "c" * 32 + ".md"
            h_mp4 = "d" * 32 + ".mp4"
            h_link = "f" * 32 + ".html"
            h_js = "e" * 32 + ".js"

            html_body = b"<!doctype html><html><body><h1>Demo</h1></body></html>"
            txt_body = b"puts 'hello'\n"
            md_body = b"# Notes\n"
            mp4_body = b"0123456789abcdef"

            (media_dir / h_html).write_bytes(html_body)
            (media_dir / h_txt).write_bytes(txt_body)
            (media_dir / h_md).write_bytes(md_body)
            (media_dir / h_mp4).write_bytes(mp4_body)
            (media_dir / h_js).write_bytes(b"alert(1)")
            (media_dir / "legacy.mp4").write_bytes(mp4_body)
            (media_dir / "demo.html").write_bytes(html_body)
            (media_dir / "notes.md").write_bytes(md_body)
            (media_dir / "file.txt").write_bytes(txt_body)
            (media_dir / "nested" / h_html).write_bytes(html_body)
            (media_dir / "nested" / "clip.mp4").write_bytes(mp4_body)
            os.symlink(media_dir / h_html, media_dir / h_link)
            os.symlink(media_dir / "legacy.mp4", media_dir / "link.mp4")
            os.symlink(outside / "secret.mp4", media_dir / "escape.mp4")

            # --- /images/ auth, headers, HEAD, ranges, confinement ---
            for hdrs, label in (
                ({}, "no auth"),
                ({"Authorization": "Bearer wrong"}, "wrong bearer"),
                ({"Cookie": "term_llm_token=wrong"}, "wrong cookie"),
                ({"x-api-key": "wrong"}, "wrong api key"),
            ):
                st, _, body = w.get("/ui/images/photo.png", headers=hdrs)
                assert st == 401 and png_bytes not in body, (label, st, body)

            # Percent-encoded cookie auth works on GET, not POST.
            st, _, body = w.get(
                "/ui/images/photo.png",
                headers={"Cookie": "term_llm_token=m%2Bed%2Fia%3D9"},
            )
            assert st == 200 and body == png_bytes, (st, body)
            st, _, _ = w.request(
                "POST",
                "/ui/images/photo.png",
                b"",
                {"Cookie": "term_llm_token=m%2Bed%2Fia%3D9"},
            )
            assert st == 401, st
            st, hdrs, _ = w.request("POST", "/ui/images/photo.png", b"", auth)
            assert st == 405 and hdrs.get("allow") == "GET, HEAD", (st, hdrs)

            # Regular image + nested + passive CSP on HTML under /images/
            st, hdrs, body = w.get("/ui/images/photo.png", headers=auth)
            assert st == 200 and body == png_bytes, (st, body)
            assert hdrs["content-type"] == "image/png", hdrs
            assert hdrs["cache-control"] == "private, max-age=86400", hdrs
            assert hdrs["vary"] == "Authorization, Cookie", hdrs
            assert hdrs["content-security-policy"] == PASSIVE_CSP, hdrs
            assert hdrs["x-content-type-options"] == "nosniff", hdrs

            st, hdrs, body = w.get("/ui/images/nested/shot.jpg", headers=auth)
            assert st == 200 and hdrs["content-type"] == "image/jpeg" and body.endswith(b"JPEGDATA")

            st, hdrs, body = w.get("/ui/images/active.html", headers=auth)
            assert st == 200 and hdrs["content-security-policy"] == PASSIVE_CSP, (st, hdrs)

            st, hdrs, body = w.request("HEAD", "/ui/images/photo.png", None, auth)
            assert st == 200 and body == b"" and int(hdrs["content-length"]) == len(png_bytes), (st, hdrs, body)

            st, hdrs, body = w.get("/ui/images/photo.png", headers={**auth, "Range": "bytes=0-7"})
            assert st == 206 and body == png_bytes[:8], (st, hdrs, body)
            assert hdrs["content-range"] == f"bytes 0-7/{len(png_bytes)}", hdrs

            st, _, _ = w.get("/ui/images/photo.png", headers={**auth, "Range": "bytes=999-1000"})
            assert st == 416, st

            # Symlink inside dir allowed; traversal and escaping symlinks rejected.
            st, _, body = w.get("/ui/images/link-in.png", headers=auth)
            assert st == 200 and body == png_bytes, (st, body)
            for bad in (
                "/ui/images/",
                "/ui/images/missing.png",
                "/ui/images/link-out.png",
                "/ui/images/link-dir/secret.png",
                "/ui/images/%2e%2e/outside/secret.png",
                "/ui/images/..%2Foutside%2Fsecret.png",
            ):
                st, _, body = w.get(bad, headers=auth)
                assert st == 404 and b"SECRET" not in body, (bad, st, body)

            # --- /media/ auth & method checks ---
            for path in (f"/ui/media/{h_mp4}", f"/ui/media/{h_html}", f"/ui/media/{h_html}?download=zip", f"/ui/media/{h_html}?preview=1"):
                st, _, body = w.get(path)
                assert st == 401 and b"Demo" not in body and b"01234567" not in body, (path, st, body)

            st, hdrs, _ = w.request("POST", f"/ui/media/{h_mp4}", b"", auth)
            assert st == 405 and hdrs.get("allow") == "GET, HEAD", (st, hdrs)
            st, hdrs, _ = w.request("POST", f"/ui/media/{h_html}?download=zip", b"", auth)
            assert st == 405 and hdrs.get("allow") == "GET, HEAD", (st, hdrs)

            # Cookie auth works on /media/
            st, _, body = w.get(
                f"/ui/media/{h_mp4}",
                headers={"Cookie": "term_llm_token=m%2Bed%2Fia%3D9"},
            )
            assert st == 200 and body == mp4_body, (st, body)

            # --- /media/ allowlist, canonical names, flat-only, no symlinks ---
            for bad in (
                "/ui/media/",
                "/ui/media/demo.html",
                "/ui/media/notes.md",
                "/ui/media/file.txt",
                f"/ui/media/{'a'*32}.HTML",
                f"/ui/media/{h_js}",
                f"/ui/media/nested/{h_html}",
                "/ui/media/nested/clip.mp4",
                f"/ui/media/{h_link}",
                f"/ui/media/{h_link}?download=zip",
                "/ui/media/link.mp4",
                "/ui/media/escape.mp4",
                "/ui/media/%2e%2e/outside/secret.mp4",
                f"/ui/media/{'0'*32}.html",
            ):
                st, hdrs, body = w.get(bad, headers=auth)
                assert st == 404 and b"SECRET" not in body and "content-disposition" not in hdrs, (bad, st, hdrs, body)

            # --- /media/ passive media headers, ranges, HEAD, named downloads ---
            st, hdrs, body = w.get(f"/ui/media/{h_mp4}", headers={**auth, "Range": "bytes=4-7"})
            assert st == 206 and body == b"4567", (st, hdrs, body)
            assert hdrs["content-type"] == "video/mp4", hdrs
            assert hdrs["content-disposition"] == 'inline; filename="media.mp4"', hdrs
            assert hdrs["content-security-policy"] == PASSIVE_CSP, hdrs
            assert hdrs["cache-control"] == "private, max-age=86400", hdrs
            assert hdrs["vary"] == "Authorization, Cookie", hdrs
            assert hdrs["x-content-type-options"] == "nosniff", hdrs

            # Legacy non-canonical binary media stays inline even with ?download=
            st, hdrs, body = w.get("/ui/media/legacy.mp4?download=original.mp4", headers=auth)
            assert st == 200 and body == mp4_body, (st, body)
            assert hdrs["content-disposition"] == 'inline; filename="media.mp4"', hdrs

            # Canonical passive named downloads
            for url_path, dl, want_disp, want_ct in (
                (f"/ui/media/{h_txt}", "script.rb", "attachment; filename=script.rb.txt", "text/plain; charset=utf-8"),
                (f"/ui/media/{h_txt}", "main.go", "attachment; filename=main.go", "text/plain; charset=utf-8"),
                (f"/ui/media/{h_txt}", "spoof.HTML", "attachment; filename=spoof.HTML.txt", "text/plain; charset=utf-8"),
                (f"/ui/media/{h_txt}", "../secret.rb", "attachment; filename=media.txt", "text/plain; charset=utf-8"),
                (f"/ui/media/{h_txt}", "", "attachment; filename=media.txt", "text/plain; charset=utf-8"),
                (f"/ui/media/{h_mp4}", "original clip.mp4", 'attachment; filename="original clip.mp4"', "video/mp4"),
                (f"/ui/media/{h_md}", "notes.md", "attachment; filename=notes.md", "text/markdown; charset=utf-8"),
            ):
                q = urllib.parse.urlencode({"download": dl})
                st, hdrs, _ = w.get(f"{url_path}?{q}", headers=auth)
                assert st == 200, (dl, st)
                assert hdrs["content-type"] == want_ct, (dl, hdrs)
                assert hdrs["content-disposition"] == want_disp, (dl, hdrs["content-disposition"], want_disp)
                assert hdrs["content-security-policy"] == PASSIVE_CSP, (dl, hdrs)

            # Non-ASCII filename uses RFC 5987 UTF-8 encoding
            q = urllib.parse.urlencode({"download": 'Résumé "notes".markdown'})
            st, hdrs, body = w.get(f"/ui/media/{h_md}?{q}", headers=auth)
            assert st == 200 and body == md_body, (st, body)
            assert hdrs["content-disposition"].startswith("attachment; filename*=utf-8''"), hdrs

            # Long non-ASCII filename (encoded >512 bytes) still downloads as attachment (never dropped to inline)
            q = urllib.parse.urlencode({"download": ("é" * 90) + ".txt"})
            st, hdrs, body = w.get(f"/ui/media/{h_txt}?{q}", headers=auth)
            assert st == 200 and body == txt_body, (st, body)
            assert hdrs.get("content-disposition", "").startswith("attachment; filename"), hdrs

            # --- /media/ interactive HTML: direct, range, HEAD, ?preview=1, ?download=zip ---
            st, hdrs, body = w.get(f"/ui/media/{h_html}", headers=auth)
            assert st == 200 and body == html_body, (st, body)
            assert hdrs["content-type"] == "text/html; charset=utf-8", hdrs
            assert hdrs["content-disposition"] == 'inline; filename="media.html"', hdrs
            assert hdrs["cache-control"] == "private, no-store", hdrs
            assert hdrs["referrer-policy"] == "no-referrer", hdrs
            assert hdrs["x-dns-prefetch-control"] == "off", hdrs
            assert hdrs["content-security-policy"] == INTERACTIVE_HTML_CSP, hdrs
            assert hdrs["x-content-type-options"] == "nosniff", hdrs

            st, hdrs, body = w.get(f"/ui/media/{h_html}", headers={**auth, "Range": "bytes=0-14"})
            assert st == 206 and body == html_body[:15], (st, body)
            assert hdrs["content-security-policy"] == INTERACTIVE_HTML_CSP, hdrs

            # HTML with arbitrary ?download=demo.html stays inline interactive preview
            st, hdrs, body = w.get(f"/ui/media/{h_html}?download=demo.html", headers=auth)
            assert st == 200 and body == html_body, (st, body)
            assert hdrs["content-disposition"] == 'inline; filename="media.html"', hdrs
            assert hdrs["content-security-policy"] == INTERACTIVE_HTML_CSP, hdrs

            # HTML ?preview=1 appends snapshot script, ignores Range, works on HEAD
            st, hdrs, prev_body = w.get(f"/ui/media/{h_html}?preview=1", headers={**auth, "Range": "bytes=0-14"})
            assert st == 200 and prev_body.startswith(html_body), (st, prev_body[:60])
            assert b"term-llm:render-viewport" in prev_body and prev_body.endswith(b"</script>"), prev_body[-80:]
            assert int(hdrs["content-length"]) == len(prev_body), hdrs
            assert hdrs["content-security-policy"] == INTERACTIVE_HTML_CSP, hdrs
            assert hdrs["cache-control"] == "private, no-store", hdrs

            st, hdrs, head_body = w.request("HEAD", f"/ui/media/{h_html}?preview=1", None, auth)
            assert st == 200 and head_body == b"" and int(hdrs["content-length"]) == len(prev_body), (st, hdrs, head_body)

            # Non-matching preview queries & plain text preview do not append script
            for q in ("?preview=1&download=", "?preview=0", "?preview=1&preview=0"):
                st, _, body = w.get(f"/ui/media/{h_html}{q}", headers=auth)
                assert st == 200 and body == html_body, (q, st, len(body))
            st, hdrs, body = w.get(f"/ui/media/{h_txt}?preview=1", headers=auth)
            assert st == 200 and body == txt_body and hdrs["content-security-policy"] == PASSIVE_CSP, (st, hdrs, body)

            # HTML ?download=zip returns valid ZIP with index.html and passive CSP
            st, hdrs, zip_bytes = w.get(f"/ui/media/{h_html}?download=zip", headers=auth)
            assert st == 200, st
            assert hdrs["content-type"] == "application/zip", hdrs
            assert hdrs["content-disposition"] == 'attachment; filename="preview.zip"', hdrs
            assert hdrs["cache-control"] == "private, no-store", hdrs
            assert hdrs["content-security-policy"] == PASSIVE_CSP, hdrs
            assert hdrs["x-content-type-options"] == "nosniff", hdrs
            assert hdrs["vary"] == "Authorization, Cookie", hdrs
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                assert zf.namelist() == ["index.html"], zf.namelist()
                assert zf.read("index.html") == html_body

            st, hdrs, head_zip = w.request("HEAD", f"/ui/media/{h_html}?download=zip", None, auth)
            assert st == 200 and head_zip == b"" and hdrs["content-type"] == "application/zip", (st, hdrs, head_zip)

        # 2. Default image dir ~/Pictures/term-llm when image.output_dir is omitted
        with Web(binary) as w:
            default_img_dir = Path(w.env["HOME"]) / "Pictures" / "term-llm"
            default_img_dir.mkdir(parents=True)
            (default_img_dir / "default.png").write_bytes(png_bytes)
            st, hdrs, body = w.get("/ui/images/default.png")
            assert st == 200 and body == png_bytes and hdrs["content-type"] == "image/png", (st, hdrs, body)


if __name__ == "__main__":
    main()
