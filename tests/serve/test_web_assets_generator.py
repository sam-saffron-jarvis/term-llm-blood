#!/usr/bin/env python3
"""Test the local web UI updater, upstream mirror script, and embedded serving."""

from __future__ import annotations

import gzip
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urljoin, urlsplit

from web_fixture import Web


REPO_ROOT = Path(__file__).resolve().parents[2]
EMBED_SCRIPT = REPO_ROOT / "scripts/generate/web_assets.py"
SYNC_SCRIPT = REPO_ROOT / "scripts/generate/sync_web.py"

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Chat</title>
  <link rel="stylesheet" href="dist/app.css">
  <link rel="preload" href="dist/icons.svg" as="image" type="image/svg+xml">
</head>
<body>
  <div id="root"></div>
  <script type="module" src="dist/app.js"></script>
</body>
</html>
"""


def run_script(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )


def write_gz(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(data, mtime=0))


def write_tgz(path: Path, files: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def make_embed_fixture(root: Path, *, blood_layout: bool = True) -> None:
    static = root / ("src/internal/serveui/static" if blood_layout else "internal/serveui/static")
    dist = static / "dist"
    static.mkdir(parents=True)
    (static / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (static / "badge-96.png").write_bytes(PNG_1X1)
    (static / "icon-512.png").write_bytes(PNG_1X1)
    (static / "manifest.webmanifest").write_text('{"name":"term-llm"}\n', encoding="utf-8")

    manifest = {
        "src/main.tsx": {
            "file": "app-AbCdEf12.js",
            "css": ["app-ZyXwVu98.css"],
            "assets": ["assets/icons-MnOpQr34.svg", "assets/core-QrStUv56.wasm"],
            "isEntry": True,
        },
        "src/tiny.ts": {
            "file": "chunks/tiny-GhIjKl78.js",
        },
    }
    write_gz(dist / "asset-manifest.json.gz", json.dumps(manifest).encode("utf-8"))
    write_gz(dist / "app-AbCdEf12.js.gz", b'import "./chunks/tiny-GhIjKl78.js";\nconsole.log("ok");\n')
    write_gz(dist / "app-ZyXwVu98.css.gz", b"body { color: #111; }\n")
    write_gz(dist / "assets/icons-MnOpQr34.svg.gz", b"<svg xmlns='http://www.w3.org/2000/svg'/>\n")
    write_gz(dist / "assets/core-QrStUv56.wasm.gz", b"\x00asm\x01\x00\x00\x00")
    # Uncompressed tiny chunk, matching precompressui keeping tiny files raw.
    (dist / "chunks").mkdir(parents=True, exist_ok=True)
    (dist / "chunks/tiny-GhIjKl78.js").write_bytes(b"export const tiny = 1;\n")
    # Extra standalone bundles that must NOT be embedded in chat assets.
    write_gz(dist / "hub.js.gz", b"console.log('hub');\n")
    write_gz(dist / "proxy.js.gz", b"console.log('proxy');\n")

    frontend = root / "frontend"
    frontend.mkdir(parents=True)
    (frontend / "package.json").write_text(
        json.dumps(
            {
                "name": "fixture-webui",
                "dependencies": {
                    "alpha": "1.2.3",
                    "vendored-pkg": "file:vendor/vendored-pkg-0.1.0.tgz",
                },
                "devDependencies": {
                    "dev-only": "9.9.9",
                },
            }
        ),
        encoding="utf-8",
    )
    (frontend / "package-lock.json").write_text(
        json.dumps(
            {
                "packages": {
                    "node_modules/alpha": {
                        "version": "1.2.3",
                        "dependencies": {"beta": "2.0.0"},
                    },
                    "node_modules/beta": {
                        "version": "2.0.0",
                    },
                    "node_modules/vendored-pkg": {
                        "version": "0.1.0",
                        "resolved": "file:vendor/vendored-pkg-0.1.0.tgz",
                    },
                    "node_modules/dev-only": {
                        "version": "9.9.9",
                        "dev": True,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    alpha_dir = frontend / "node_modules/alpha"
    alpha_dir.mkdir(parents=True)
    (alpha_dir / "LICENSE").write_text("Alpha MIT License\n", encoding="utf-8")
    (alpha_dir / "LICENSE-MPL").write_text("Alpha MPL Notice\n", encoding="utf-8")

    beta_dir = frontend / "node_modules/beta"
    beta_dir.mkdir(parents=True)
    (beta_dir / "LICENSE.md").write_text("Beta BSD License\n", encoding="utf-8")

    dev_dir = frontend / "node_modules/dev-only"
    dev_dir.mkdir(parents=True)
    (dev_dir / "LICENSE").write_text("Dev Only License\n", encoding="utf-8")

    write_tgz(
        frontend / "vendor/vendored-pkg-0.1.0.tgz",
        {"package/LICENSE": b"Vendored Apache License\r\n"},
    )


def test_embed_generator_roundtrip_and_guards() -> None:
    with tempfile.TemporaryDirectory(prefix="web-assets-test-") as tmp:
        root = Path(tmp)
        source = root / "local-repo"
        out = root / "out"
        make_embed_fixture(source, blood_layout=True)

        # 1. Generate from prebuilt dist into isolated out dir.
        res = run_script(EMBED_SCRIPT, str(source), "--from-dist", "--out-dir", str(out))
        assert res.returncode == 0, (res.stdout, res.stderr)

        assets_path = out / "src/internal/serveui/assets.inc"
        notices_path = out / "licenses/WEB-NOTICES.md"
        assert assets_path.is_file() and notices_path.is_file()
        assert stat.S_IMODE(assets_path.stat().st_mode) == 0o644
        assert stat.S_IMODE(notices_path.stat().st_mode) == 0o644

        assets_text = assets_path.read_text(encoding="utf-8")
        assert assets_text.startswith(
            "// Generated by scripts/generate/web_assets.py from frontend/ and src/internal/serveui/static/."
        )
        assert r'<meta charset=\"utf-8\">\n  <base href=\"@BASE@/\">' in assets_text
        assert r'href=\"dist/app-ZyXwVu98.css\"' in assets_text
        assert r'src=\"dist/app-AbCdEf12.js\"' in assets_text
        assert r'href=\"dist/assets/icons-MnOpQr34.svg\"' in assets_text
        assert "<title>@TITLE@</title>" in assets_text
        assert "@SCRIPT@</head>" in assets_text

        routes = dict(re.findall(r'^\{"([^"]+)","([^"]+)",', assets_text, re.M))
        assert routes == {
            "/badge-96.png": "image/png",
            "/dist/app-AbCdEf12.js": "text/javascript; charset=utf-8",
            "/dist/app-ZyXwVu98.css": "text/css; charset=utf-8",
            "/dist/assets/core-QrStUv56.wasm": "application/wasm",
            "/dist/assets/icons-MnOpQr34.svg": "image/svg+xml",
            "/dist/chunks/tiny-GhIjKl78.js": "text/javascript; charset=utf-8",
            "/icon-512.png": "image/png",
            "/manifest.webmanifest": "application/manifest+json",
        }, routes
        assert "/dist/hub.js" not in routes and "/dist/proxy.js" not in routes

        notices_text = notices_path.read_text(encoding="utf-8")
        assert notices_text.startswith("# Frontend dependencies\n\n")
        assert "## alpha 1.2.3\n\nAlpha MIT License\n\nAlpha MPL Notice" in notices_text
        assert "## beta 2.0.0\n\nBeta BSD License" in notices_text
        assert "## vendored-pkg 0.1.0\n\nVendored Apache License" in notices_text
        assert "dev-only" not in notices_text

        # 2. --check passes when up to date, fails without rewriting when stale.
        check_ok = run_script(EMBED_SCRIPT, str(source), "--from-dist", "--check", "--out-dir", str(out))
        assert check_ok.returncode == 0, (check_ok.stdout, check_ok.stderr)

        notices_path.write_text("# stale\n", encoding="utf-8")
        check_stale = run_script(EMBED_SCRIPT, str(source), "--from-dist", "--check", "--out-dir", str(out))
        assert check_stale.returncode == 1, (check_stale.stdout, check_stale.stderr)
        assert "licenses/WEB-NOTICES.md" in check_stale.stderr
        assert notices_path.read_text(encoding="utf-8") == "# stale\n", "--check must not modify files"

        # 3. Default Vite build mode fails cleanly when node_modules lacks vite (no silent mutation).
        no_vite = run_script(EMBED_SCRIPT, str(source), "--out-dir", str(out))
        assert no_vite.returncode != 0
        assert "--install" in no_vite.stderr and "--from-dist" in no_vite.stderr

        # 4. Symlink refusal: a symlink inside dist must fail closed and leave out untouched.
        outside = root / "secret.txt"
        outside.write_text("do-not-embed", encoding="utf-8")
        tiny = source / "src/internal/serveui/static/dist/chunks/tiny-GhIjKl78.js"
        tiny.unlink()
        tiny.symlink_to(outside)
        before_assets = assets_path.read_text(encoding="utf-8")
        sym_fail = run_script(EMBED_SCRIPT, str(source), "--from-dist", "--skip-notices", "--out-dir", str(out))
        assert sym_fail.returncode != 0
        assert "symlink" in sym_fail.stderr.lower()
        assert assets_path.read_text(encoding="utf-8") == before_assets
        tiny.unlink()
        tiny.write_bytes(b"export const tiny = 1;\n")

        # 5. Manifest traversal refusal: ".." in asset-manifest.json must fail closed.
        bad_manifest = {
            "src/main.tsx": {
                "file": "../escape-AbCdEf12.js",
                "css": ["app-ZyXwVu98.css"],
                "isEntry": True,
            }
        }
        write_gz(
            source / "src/internal/serveui/static/dist/asset-manifest.json.gz",
            json.dumps(bad_manifest).encode("utf-8"),
        )
        trav_fail = run_script(EMBED_SCRIPT, str(source), "--from-dist", "--skip-notices", "--out-dir", str(out))
        assert trav_fail.returncode != 0
        assert "invalid manifest asset path" in trav_fail.stderr.lower()
        assert assets_path.read_text(encoding="utf-8") == before_assets


def make_upstream_mirror_fixture(upstream: Path) -> None:
    fe = upstream / "frontend"
    (fe / "src/domain").mkdir(parents=True)
    (fe / "src/platform").mkdir(parents=True)
    (fe / "package.json").write_text(
        '{\n'
        '  "scripts": {\n'
        '    "build": "npm run build:chat && npm run build:hub && npm run build:proxy && npm run build:compress",\n'
        '    "build:compress": "go run ../cmd/precompressui",\n'
        '    "test": "vitest run"\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )
    (fe / "vite.config.ts").write_text(
        "export default { outDir: resolve(import.meta.dirname, '../internal/serveui/static/dist') };\n",
        encoding="utf-8",
    )
    (fe / "src/domain/emoji-search.ts").write_text(
        "import catalog from '../../../internal/emoji/catalog.json';\nexport default catalog;\n",
        encoding="utf-8",
    )
    (fe / "src/platform/service-worker.test.ts").write_text(
        "const p = new URL('../internal/serveui/static/sw.js', import.meta.url);\n",
        encoding="utf-8",
    )
    # Ignored directory inside upstream that must NOT be copied.
    (fe / "node_modules/ignored-pkg").mkdir(parents=True)
    (fe / "node_modules/ignored-pkg/index.js").write_text("ignored\n", encoding="utf-8")

    static = upstream / "internal/serveui/static"
    static.mkdir(parents=True)
    (static / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (static / "sw.js").write_text("// sw\n", encoding="utf-8")
    (static / "dist").mkdir()
    (static / "dist/stale.js").write_text("ignore\n", encoding="utf-8")

    emoji = upstream / "internal/emoji"
    (emoji / "testdata").mkdir(parents=True)
    (emoji / "catalog.json").write_text('[["😀","grinning face","smile"]]\n', encoding="utf-8")
    (emoji / "testdata/search_parity.json").write_text("[]\n", encoding="utf-8")


def test_sync_mirror_and_guards() -> None:
    with tempfile.TemporaryDirectory(prefix="sync-web-test-") as tmp:
        root = Path(tmp)
        upstream = root / "upstream"
        dest = root / "dest"
        make_upstream_mirror_fixture(upstream)

        # Pre-seed local ignored dirs + an obsolete tracked file that sync must prune.
        (dest / "frontend/node_modules/keep-me").mkdir(parents=True)
        (dest / "frontend/node_modules/keep-me/ok.txt").write_text("keep\n", encoding="utf-8")
        (dest / "frontend/src/obsolete.ts").mkdir(parents=True)
        (dest / "frontend/src/obsolete.ts").rmdir()
        (dest / "frontend/src/obsolete.ts").write_text("remove me\n", encoding="utf-8")
        (dest / "src/internal/serveui/static/dist").mkdir(parents=True)
        (dest / "src/internal/serveui/static/dist/keep-dist.js").write_text("keep\n", encoding="utf-8")

        res = run_script(SYNC_SCRIPT, str(upstream), "--no-build", "--out-dir", str(dest))
        assert res.returncode == 0, (res.stdout, res.stderr)

        # Verify adaptations were applied cleanly.
        pkg = (dest / "frontend/package.json").read_text(encoding="utf-8")
        assert '"build:embed": "python3 -B ../scripts/generate/web_assets.py --from-dist",' in pkg
        assert "go run ../cmd/precompressui" not in pkg
        assert "../src/internal/serveui/static/dist" in (dest / "frontend/vite.config.ts").read_text(encoding="utf-8")
        assert "../../../src/internal/emoji/catalog.json" in (
            dest / "frontend/src/domain/emoji-search.ts"
        ).read_text(encoding="utf-8")
        assert "../src/internal/serveui/static/sw.js" in (
            dest / "frontend/src/platform/service-worker.test.ts"
        ).read_text(encoding="utf-8")

        # Verify static + emoji files mirrored, obsolete file pruned, ignored dirs preserved.
        assert (dest / "src/internal/serveui/static/index.html").is_file()
        assert (dest / "src/internal/serveui/static/sw.js").is_file()
        assert (dest / "src/internal/emoji/catalog.json").is_file()
        assert (dest / "src/internal/emoji/testdata/search_parity.json").is_file()
        assert not (dest / "frontend/src/obsolete.ts").exists()
        assert not (dest / "frontend/node_modules/ignored-pkg").exists()
        assert (dest / "frontend/node_modules/keep-me/ok.txt").is_file()
        assert (dest / "src/internal/serveui/static/dist/keep-dist.js").is_file()
        assert not (dest / "src/internal/serveui/static/dist/stale.js").exists()

        # --check --no-build passes when in sync, fails without rewriting when drifted.
        ok = run_script(SYNC_SCRIPT, str(upstream), "--check", "--no-build", "--out-dir", str(dest))
        assert ok.returncode == 0, (ok.stdout, ok.stderr)

        (dest / "src/internal/serveui/static/sw.js").write_text("// drifted\n", encoding="utf-8")
        drifted = run_script(SYNC_SCRIPT, str(upstream), "--check", "--no-build", "--out-dir", str(dest))
        assert drifted.returncode == 1
        assert (dest / "src/internal/serveui/static/sw.js").read_text(encoding="utf-8") == "// drifted\n"

        # Symlink in upstream must fail closed without touching dest.
        outside = root / "secret.txt"
        outside.write_text("nope\n", encoding="utf-8")
        (upstream / "frontend/src/link.ts").symlink_to(outside)
        sym = run_script(SYNC_SCRIPT, str(upstream), "--no-build", "--out-dir", str(dest))
        assert sym.returncode != 0
        assert "symlink" in sym.stderr.lower()
        assert not (dest / "frontend/src/link.ts").exists()


class ShellLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.preload_images: list[str] = []
        self.scripts: list[str] = []
        self.meta_charset_pos = -1
        self.base_pos = -1
        self._pos = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._pos += 1
        values = dict(attrs)
        if tag == "meta" and (values.get("charset") or "").lower() == "utf-8":
            self.meta_charset_pos = self._pos
        elif tag == "base":
            self.base_pos = self._pos
        elif tag == "link" and "preload" in (values.get("rel") or "").lower().split():
            if values.get("as") == "image" and values.get("href"):
                self.preload_images.append(values["href"])
        elif tag == "script" and values.get("src"):
            self.scripts.append(values["src"])


def test_embedded_web_bundle_served(binary: str) -> None:
    base = "/ui"
    with Web(binary, "--base-path", base) as w:
        shell = base + "/"
        status, headers, body = w.get(shell)
        assert status == 200 and headers.get("content-type", "").startswith("text/html")
        links = ShellLinks()
        links.feed(body.decode("utf-8"))
        links.close()
        assert 0 < links.meta_charset_pos < links.base_pos, (links.meta_charset_pos, links.base_pos)

        # Verify preloaded hashed icon sprite SVG is served with image/svg+xml.
        assert links.preload_images, "expected preloaded icon sprite in shell HTML"
        icon_url = urlsplit(urljoin(shell, links.preload_images[0]))
        status, headers, svg = w.get(icon_url.path)
        assert status == 200, (icon_url.path, status)
        assert headers.get("content-type", "").split(";", 1)[0].strip() == "image/svg+xml", headers
        assert b"<svg" in svg

        # Verify static module imports referenced from the entry script are served.
        assert links.scripts
        entry_url = urlsplit(urljoin(shell, links.scripts[0]))
        status, _, entry_js = w.get(entry_url.path)
        assert status == 200
        imports = re.findall(r'from"\.(/chunks/[^"]+\.js)"', entry_js.decode("utf-8"))
        assert imports, "expected hashed chunk imports in entry script"
        for rel in imports[:3]:
            chunk_path = urlsplit(urljoin(entry_url.path, "." + rel)).path
            status, headers, chunk = w.get(chunk_path)
            assert status == 200 and len(chunk) > 0, (chunk_path, status)
            assert headers.get("content-type", "").startswith("text/javascript"), (chunk_path, headers)


def main(binary: str) -> None:
    test_embed_generator_roundtrip_and_guards()
    test_sync_mirror_and_guards()
    test_embedded_web_bundle_served(binary)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit("usage: test_web_assets_generator.py /absolute/path/to/term-llm")
    main(sys.argv[1])
