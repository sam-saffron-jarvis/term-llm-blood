#!/usr/bin/env python3
"""Build the local web UI via Vite and embed it into src/internal/serveui/assets.inc.

Usage:
    python3 scripts/generate/web_assets.py [ROOT] [options]

By default, ROOT is this repository (reading frontend/ and
src/internal/serveui/static/). The script can also target an external layout
containing internal/serveui/static/.

Modes:
  (default)     Run local Vite chat build into a temporary directory, then
                generate src/internal/serveui/assets.inc and licenses/WEB-NOTICES.md.
  --from-dist   Skip Vite and read prebuilt static/dist/ (called by `npm run build`).
  --install     Run `npm --prefix frontend ci` if node_modules is missing or stale.
  --check       Verify checked-in assets.inc and WEB-NOTICES.md match sources
                without modifying any files.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
from typing import NoReturn


REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_REL = Path("src/internal/serveui/assets.inc")
NOTICES_REL = Path("licenses/WEB-NOTICES.md")
STATIC_FILES = ("badge-96.png", "icon-512.png", "manifest.webmanifest")
ICON_PRELOAD = '<link rel="preload" href="dist/icons.svg" as="image" type="image/svg+xml">'
HASHED_NAME = re.compile(r"-[A-Za-z0-9_-]{8,}\.[a-zA-Z0-9]+$")
ICON_SPRITE = re.compile(r"^assets/icons-[A-Za-z0-9_-]{8,}\.svg$")
LICENSE_NAME = re.compile(r"^licen[cs]e(?:$|[-._])", re.IGNORECASE)

MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".mjs": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".webmanifest": "application/manifest+json",
    ".woff2": "font/woff2",
}

C_ESCAPE = [
    chr(n) if 32 <= n <= 126 and n not in (34, 63, 92) else f"\\{n:03o}"
    for n in range(256)
]


def fail(message: str) -> NoReturn:
    raise SystemExit(f"web_assets: {message}")


def check_no_symlinks(path: Path, root: Path) -> None:
    resolved_root = root.resolve()
    rel = path.relative_to(root)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            fail(f"refusing symlink in asset tree: {cur}")
    if not path.resolve().is_relative_to(resolved_root):
        fail(f"path escapes root {root}: {path}")


def read_regular_file(path: Path, root: Path) -> bytes:
    if not os.path.lexists(path):
        fail(f"missing required file: {path}")
    check_no_symlinks(path, root)
    if not path.is_file():
        fail(f"not a regular file: {path}")
    return path.read_bytes()


def find_static_dir(source: Path) -> Path:
    for rel in ("src/internal/serveui/static", "internal/serveui/static"):
        candidate = source / rel
        if candidate.is_dir():
            return candidate
    fail(
        f"missing src/internal/serveui/static (or internal/serveui/static) under {source}; "
        "run `make update-web` to mirror web assets first"
    )


def node_modules_fresh(frontend: Path) -> bool:
    vite_bin = frontend / "node_modules/.bin/vite"
    if not vite_bin.exists():
        return False
    inputs = [p for p in (frontend / "package.json", frontend / "package-lock.json") if p.is_file()]
    if not inputs:
        return False
    newest_input = max(p.stat().st_mtime for p in inputs)
    stamps = [
        p
        for p in (
            frontend / "node_modules/.term-llm-install-stamp",
            frontend / "node_modules/.package-lock.json",
        )
        if p.is_file()
    ]
    if not stamps:
        return False
    return max(p.stat().st_mtime for p in stamps) >= newest_input


def ensure_frontend_deps(frontend: Path, install: bool) -> Path:
    if not node_modules_fresh(frontend):
        if not install:
            fail(
                f"{frontend / 'node_modules'} is missing or older than package-lock.json; "
                "run `make frontend-deps` (or pass --install), or pass --from-dist to embed "
                "an existing static/dist directory"
            )
        proc = subprocess.run(
            ["npm", "--prefix", str(frontend), "ci"],
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            fail(f"`npm --prefix {frontend} ci` exited with status {proc.returncode}")
        (frontend / "node_modules/.term-llm-install-stamp").touch()
    vite_bin = frontend / "node_modules/.bin/vite"
    if not vite_bin.exists():
        fail(f"missing Vite binary at {vite_bin}")
    return vite_bin


def build_chat_dist(source: Path, out_dist: Path, install: bool, verbose: bool) -> None:
    frontend = source / "frontend"
    if not (frontend / "package.json").is_file():
        fail(f"missing {frontend / 'package.json'}; run `make update-web` or pass --from-dist")
    vite_bin = ensure_frontend_deps(frontend, install=install)
    proc = subprocess.run(
        [str(vite_bin), "build", "--outDir", str(out_dist), "--emptyOutDir"],
        cwd=str(frontend),
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        fail(f"Vite build failed with status {proc.returncode}")
    if verbose:
        sys.stdout.write(proc.stdout)
        sys.stderr.write(proc.stderr)


def validate_manifest_rel(rel: str) -> str:
    if not isinstance(rel, str) or not rel or rel != rel.strip():
        fail(f"invalid manifest asset path: {rel!r}")
    if rel.startswith("/") or "\\" in rel or rel.endswith(".gz"):
        fail(f"invalid manifest asset path: {rel!r}")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        fail(f"invalid manifest asset path: {rel!r}")
    if not HASHED_NAME.search(rel):
        fail(f"unhashed chat asset in manifest: {rel!r}")
    return rel


def read_dist_file(dist: Path, rel: str) -> bytes:
    raw_path = dist / rel
    gz_path = dist / (rel + ".gz")
    if os.path.lexists(raw_path):
        return read_regular_file(raw_path, dist)
    if os.path.lexists(gz_path):
        return gzip.decompress(read_regular_file(gz_path, dist))
    fail(f"missing chat asset dist/{rel}")


def load_manifest(dist: Path) -> tuple[str, str, list[str], str]:
    manifest_raw = dist / "asset-manifest.json"
    manifest_gz = dist / "asset-manifest.json.gz"
    if os.path.lexists(manifest_raw):
        data = read_regular_file(manifest_raw, dist)
    elif os.path.lexists(manifest_gz):
        data = gzip.decompress(read_regular_file(manifest_gz, dist))
    else:
        fail(f"missing asset-manifest.json(.gz) under {dist}")
    try:
        manifest = json.loads(data)
    except json.JSONDecodeError as exc:
        fail(f"invalid asset-manifest.json: {exc}")
    if not isinstance(manifest, dict) or not manifest:
        fail("asset-manifest.json must be a non-empty JSON object")

    files: set[str] = set()
    entry_js = ""
    entry_css: list[str] = []
    for key, entry in manifest.items():
        if not isinstance(entry, dict):
            fail(f"invalid manifest entry {key!r}")
        file_rel = validate_manifest_rel(entry.get("file", ""))
        files.add(file_rel)
        css_list = entry.get("css") or []
        assets_list = entry.get("assets") or []
        if not isinstance(css_list, list) or not isinstance(assets_list, list):
            fail(f"invalid css/assets list for manifest entry {key!r}")
        for css_rel in css_list:
            files.add(validate_manifest_rel(css_rel))
        for asset_rel in assets_list:
            files.add(validate_manifest_rel(asset_rel))
        if entry.get("isEntry") is True:
            if entry_js:
                fail("asset-manifest.json has multiple chat entries")
            entry_js = file_rel
            entry_css = list(css_list)

    if not entry_js or len(entry_css) != 1:
        fail("asset-manifest.json must contain one JS entry and one entry stylesheet")

    sorted_files = sorted(files)
    sprites = [rel for rel in sorted_files if ICON_SPRITE.match(rel)]
    if len(sprites) > 1:
        fail(f"multiple icon sprites in manifest: {sprites}")
    return entry_js, entry_css[0], sorted_files, (sprites[0] if sprites else "")


def replace_exactly_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        fail(f"expected exactly one {label} ({old!r}) in index.html, found {count}")
    return text.replace(old, new, 1)


def render_index(static_dir: Path, entry_js: str, entry_css: str, icon_sprite: str) -> str:
    html = read_regular_file(static_dir / "index.html", static_dir).decode("utf-8")
    html = replace_exactly_once(html, 'href="dist/app.css"', f'href="dist/{entry_css}"', "entry stylesheet")
    html = replace_exactly_once(html, 'src="dist/app.js"', f'src="dist/{entry_js}"', "entry script")
    if icon_sprite:
        html = replace_exactly_once(html, 'href="dist/icons.svg"', f'href="dist/{icon_sprite}"', "icon sprite preload")
    else:
        html = "\n".join(line for line in html.splitlines() if ICON_PRELOAD not in line) + (
            "\n" if html.endswith("\n") else ""
        )
    html = replace_exactly_once(
        html,
        '<meta charset="utf-8">',
        '<meta charset="utf-8">\n  <base href="@BASE@/">',
        "charset meta tag",
    )
    html = replace_exactly_once(html, "<title>Chat</title>", "<title>@TITLE@</title>", "title tag")
    html = replace_exactly_once(html, "</head>", "@SCRIPT@</head>", "closing head tag")
    return html


def mime_for_route(route: str) -> str:
    ext = Path(route).suffix.lower()
    if ext not in MIME_TYPES:
        fail(f"unsupported web asset extension {ext!r} for route {route}")
    return MIME_TYPES[ext]


def format_c_bytes(data: bytes) -> list[str]:
    chunks = []
    escape = C_ESCAPE
    for off in range(0, len(data), 512):
        chunks.append('"' + "".join(escape[b] for b in data[off : off + 512]) + '"')
    return chunks or ['""']


def render_assets_inc(static_dir: Path, dist: Path) -> tuple[str, dict[str, object]]:
    entry_js, entry_css, manifest_files, icon_sprite = load_manifest(dist)
    html = render_index(static_dir, entry_js, entry_css, icon_sprite)

    assets: list[tuple[str, str, bytes]] = []
    for name in STATIC_FILES:
        route = "/" + name
        data = read_regular_file(static_dir / name, static_dir)
        assets.append((route, mime_for_route(route), data))
    for rel in manifest_files:
        route = "/dist/" + rel
        data = read_dist_file(dist, rel)
        assets.append((route, mime_for_route(route), data))
    assets.sort(key=lambda item: item[0])

    lines = [
        "// Generated by scripts/generate/web_assets.py from frontend/ and src/internal/serveui/static/. Do not edit.",
        "static const char web_index[] = " + json.dumps(html, ensure_ascii=False) + ";",
        "static const struct {const char *route,*mime,*data; size_t size;} web_assets[]={",
    ]
    total_bytes = 0
    katex_woff2 = 0
    for route, mime, data in assets:
        total_bytes += len(data)
        if route.startswith("/dist/assets/KaTeX_") and route.endswith(".woff2"):
            katex_woff2 += 1
        lines.append("{" + json.dumps(route) + "," + json.dumps(mime) + ",")
        lines.extend(format_c_bytes(data))
        lines.append(f",{len(data)}}},")
    lines.append("};")
    lines.append("")

    stats = {
        "entry_js": f"dist/{entry_js}",
        "entry_css": f"dist/{entry_css}",
        "icon_sprite": f"dist/{icon_sprite}" if icon_sprite else "",
        "asset_count": len(assets),
        "total_bytes": total_bytes,
        "katex_woff2": katex_woff2,
    }
    return "\n".join(lines), stats


def resolve_lock_package(packages: dict[str, dict], parent_key: str, dep_name: str) -> str | None:
    prefix = parent_key
    while prefix:
        candidate = f"{prefix}/node_modules/{dep_name}"
        if candidate in packages:
            return candidate
        marker = prefix.rfind("/node_modules/")
        prefix = prefix[:marker] if marker != -1 else ""
    candidate = f"node_modules/{dep_name}"
    return candidate if candidate in packages else None


def read_package_licenses(frontend: Path, pkg_key: str, entry: dict) -> str:
    pkg_dir = frontend / pkg_key
    if pkg_dir.is_dir():
        lic_paths = sorted(
            p for p in pkg_dir.iterdir()
            if not p.is_symlink() and p.is_file() and LICENSE_NAME.match(p.name)
        )
        if lic_paths:
            parts = [p.read_text(encoding="utf-8").strip() for p in lic_paths]
            return "\n\n".join(part for part in parts if part)

    resolved = entry.get("resolved", "")
    if isinstance(resolved, str) and resolved.startswith("file:"):
        tgz_path = (frontend / resolved.removeprefix("file:")).resolve()
        if tgz_path.is_file() and tgz_path.is_relative_to(frontend.resolve()):
            with tarfile.open(tgz_path, "r:gz") as tf:
                members = sorted(
                    (
                        m
                        for m in tf.getmembers()
                        if m.isfile()
                        and len(Path(m.name).parts) == 2
                        and LICENSE_NAME.match(Path(m.name).name)
                    ),
                    key=lambda m: Path(m.name).name,
                )
                parts = []
                for member in members:
                    handle = tf.extractfile(member)
                    if handle is not None:
                        text = handle.read().decode("utf-8").replace("\r\n", "\n").strip()
                        if text:
                            parts.append(text)
                if parts:
                    return "\n\n".join(parts)

    fail(
        f"cannot find license text for runtime dependency {pkg_key} "
        "(run `make frontend-deps` or pass --skip-notices)"
    )


def render_web_notices(source: Path) -> tuple[str, int]:
    frontend = source / "frontend"
    pkg_path = frontend / "package.json"
    lock_path = frontend / "package-lock.json"
    if not pkg_path.is_file() or not lock_path.is_file():
        fail(f"missing {pkg_path} or {lock_path}; pass --skip-notices if building without frontend/")
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    packages = lock.get("packages") or {}

    queue: list[tuple[str, str]] = [("", name) for name in (pkg.get("dependencies") or {})]
    seen_keys: set[str] = set()
    resolved_deps: dict[tuple[str, str], tuple[str, dict]] = {}

    while queue:
        parent_key, dep_name = queue.pop(0)
        pkg_key = resolve_lock_package(packages, parent_key, dep_name)
        if pkg_key is None:
            fail(f"runtime dependency {dep_name!r} missing from {lock_path}")
        if pkg_key in seen_keys:
            continue
        seen_keys.add(pkg_key)
        entry = packages[pkg_key]
        version = entry.get("version")
        if not isinstance(version, str) or not version:
            fail(f"missing version for {pkg_key} in {lock_path}")
        resolved_deps[(dep_name, version)] = (pkg_key, entry)
        for next_dep in entry.get("dependencies") or {}:
            queue.append((pkg_key, next_dep))
        for next_dep in entry.get("optionalDependencies") or {}:
            if resolve_lock_package(packages, pkg_key, next_dep) is not None:
                queue.append((pkg_key, next_dep))

    sections = ["# Frontend dependencies"]
    for (name, version), (pkg_key, entry) in sorted(resolved_deps.items()):
        license_text = read_package_licenses(frontend, pkg_key, entry)
        sections.append(f"## {name} {version}\n\n{license_text}")
    tail = "\n\n" + "\n\n\n".join(sections[1:]) if len(sections) > 1 else ""
    body = sections[0] + tail + "\n"
    return body, len(resolved_deps)


def sync_file(path: Path, content: str, check: bool) -> bool:
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    if existing == content:
        return False
    if check:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the local frontend with Vite and embed it into src/internal/serveui/assets.inc.",
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=str(REPO_ROOT),
        help="Repository root containing frontend/ and static web assets (default: this repository).",
    )
    parser.add_argument(
        "--from-dist",
        "--no-build",
        dest="from_dist",
        action="store_true",
        help="Skip Vite build and read existing static/dist/ under SOURCE.",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Run `npm ci` in SOURCE/frontend if node_modules is missing or stale.",
    )
    parser.add_argument(
        "--skip-notices",
        action="store_true",
        help="Do not regenerate licenses/WEB-NOTICES.md.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify checked-in files match SOURCE without writing.",
    )
    parser.add_argument(
        "--out-dir",
        default=str(REPO_ROOT),
        help="Repository root to write generated outputs into (default: this checkout).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show Vite build output.",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    source = Path(args.source).resolve()
    out_root = Path(args.out_dir).resolve()
    static_dir = find_static_dir(source)

    if args.from_dist:
        dist_dir = static_dir / "dist"
        if not dist_dir.is_dir():
            fail(f"missing prebuilt {dist_dir}; run `make frontend` first or omit --from-dist")
        assets_inc, stats = render_assets_inc(static_dir, dist_dir)
        mode = "from existing dist"
    else:
        with tempfile.TemporaryDirectory(prefix="term-llm-web-") as tmp:
            dist_dir = Path(tmp) / "dist"
            build_chat_dist(
                source,
                dist_dir,
                install=args.install and not args.check,
                verbose=args.verbose,
            )
            assets_inc, stats = render_assets_inc(static_dir, dist_dir)
        mode = "built via Vite"

    changed: list[str] = []
    assets_path = out_root / ASSETS_REL
    if sync_file(assets_path, assets_inc, check=args.check):
        changed.append(str(ASSETS_REL))

    notices_count: int | None = None
    if not args.skip_notices:
        notices_md, notices_count = render_web_notices(source)
        notices_path = out_root / NOTICES_REL
        if sync_file(notices_path, notices_md, check=args.check):
            changed.append(str(NOTICES_REL))

    katex_count = stats["katex_woff2"]
    if katex_count != 20:
        print(
            f"warning: embedded {katex_count} KaTeX WOFF2 fonts (expected 20); review licenses/KATEX-FONTS.txt",
            file=sys.stderr,
        )

    summary = (
        f"web UI ({mode}): "
        f"{stats['asset_count']} assets ({stats['total_bytes']:,} bytes), "
        f"entry {stats['entry_js']} + {stats['entry_css']}"
    )
    if notices_count is not None:
        summary += f", {notices_count} runtime dependency notices"

    if args.check:
        if changed:
            print(f"stale ({summary}): {', '.join(changed)}", file=sys.stderr)
            return 1
        print(f"up to date ({summary})")
        return 0

    if changed:
        print(f"updated {', '.join(changed)} ({summary})")
    else:
        print(f"unchanged ({summary})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
