#!/usr/bin/env python3
"""Mirror web UI sources and static assets from an upstream term-llm checkout,
then build locally with Vite and refresh embedded assets and notices.

Usage:
    python3 scripts/generate/sync_web.py [SOURCE] [options]

By default, SOURCE is $GO_CHECKOUT or ../term-llm relative to this repository.
Mirrored paths:
    frontend/                              <- SOURCE/frontend/
    src/internal/serveui/static/           <- SOURCE/internal/serveui/static/
    src/internal/emoji/catalog.json        <- SOURCE/internal/emoji/catalog.json
    src/internal/emoji/testdata/search_parity.json
                                           <- SOURCE/internal/emoji/testdata/search_parity.json

A small, explicit adaptation table updates relative `internal/` references in
`frontend/` to `src/internal/` and replaces the Go `precompressui` build step
with local `scripts/generate/web_assets.py --from-dist`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from typing import NoReturn


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = REPO_ROOT.parent / "term-llm"

IGNORED_DIRS = {
    "node_modules",
    "dist",
    "test-results",
    "playwright-report",
    "coverage",
    "__pycache__",
}
IGNORED_FILES = {".DS_Store"}

SINGLE_FILES = (
    ("internal/emoji/catalog.json", "src/internal/emoji/catalog.json"),
    (
        "internal/emoji/testdata/search_parity.json",
        "src/internal/emoji/testdata/search_parity.json",
    ),
)

# Exact path/script adaptations from Go's top-level `internal/` layout to Blood's
# `src/internal/` layout, keeping Prettier formatting intact.
ADAPTATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "frontend/package.json": (
        (
            '"build": "npm run build:chat && npm run build:hub && npm run build:proxy && npm run build:compress",',
            '"build": "npm run build:chat && npm run build:hub && npm run build:proxy && npm run build:embed",',
        ),
        (
            '"build:compress": "go run ../cmd/precompressui",',
            '"build:embed": "python3 -B ../scripts/generate/web_assets.py --from-dist",',
        ),
    ),
    "frontend/vite.config.ts": (
        (
            "resolve(import.meta.dirname, '../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/vite.hub.config.ts": (
        (
            "resolve(import.meta.dirname, '../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/vite.proxy.config.ts": (
        (
            "resolve(import.meta.dirname, '../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/src/domain/emoji-search.ts": (
        (
            "'../../../internal/emoji/catalog.json'",
            "'../../../src/internal/emoji/catalog.json'",
        ),
    ),
    "frontend/src/domain/emoji-search.test.ts": (
        (
            "'../../../internal/emoji/testdata/search_parity.json'",
            "'../../../src/internal/emoji/testdata/search_parity.json'",
        ),
    ),
    "frontend/src/platform/service-worker.test.ts": (
        (
            "'../internal/serveui/static/sw.js'",
            "'../src/internal/serveui/static/sw.js'",
        ),
    ),
    "frontend/e2e/extensions.spec.ts": (
        (
            "route.fulfill({ path: '../internal/serveui/static/icon-512.png', contentType: 'image/png' }),",
            "route.fulfill({\n"
            "        path: '../src/internal/serveui/static/icon-512.png',\n"
            "        contentType: 'image/png',\n"
            "      }),",
        ),
    ),
    "frontend/e2e/proxy-layout.spec.ts": (
        (
            "resolve(import.meta.dirname, '../../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/e2e/proxy-request-capture.spec.ts": (
        (
            "resolve(import.meta.dirname, '../../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/e2e/proxy-request-insights.spec.ts": (
        (
            "resolve(import.meta.dirname, '../../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/e2e/proxy-request-live.spec.ts": (
        (
            "resolve(import.meta.dirname, '../../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../../src/internal/serveui/static/dist')",
        ),
    ),
    "frontend/e2e/proxy-timeline.spec.ts": (
        (
            "resolve(import.meta.dirname, '../../internal/serveui/static/dist')",
            "resolve(import.meta.dirname, '../../src/internal/serveui/static/dist')",
        ),
    ),
}


def fail(message: str) -> NoReturn:
    raise SystemExit(f"sync_web: {message}")


def check_no_symlinks(path: Path, root: Path) -> None:
    resolved_root = root.resolve()
    rel = path.relative_to(root)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            fail(f"refusing symlink in upstream tree: {cur}")
    if not path.resolve().is_relative_to(resolved_root):
        fail(f"path escapes upstream root {root}: {path}")


def is_git_root(source: Path) -> bool:
    try:
        top = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "--show-toplevel"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return Path(top).resolve() == source.resolve()
    except (OSError, subprocess.CalledProcessError):
        return False


def describe_source(source: Path) -> str:
    if not is_git_root(source):
        return "local"
    try:
        desc = subprocess.check_output(
            ["git", "-C", str(source), "describe", "--tags", "--always"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        status = subprocess.check_output(
            [
                "git",
                "-C",
                str(source),
                "status",
                "--porcelain",
                "--",
                "frontend",
                "internal/serveui/static",
                "internal/emoji",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return f"{desc}-dirty" if status else desc
    except (OSError, subprocess.CalledProcessError):
        return "local"


def list_tree_files(source: Path, rel_root: str) -> list[str]:
    if is_git_root(source):
        out = subprocess.check_output(
            ["git", "-C", str(source), "ls-files", "-z", "--", rel_root],
            stderr=subprocess.PIPE,
        )
        return sorted(p.decode("utf-8") for p in out.split(b"\0") if p)

    base = source / rel_root
    if not base.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for name in sorted(filenames):
            if name in IGNORED_FILES:
                continue
            full = Path(dirpath) / name
            found.append(full.relative_to(source).as_posix())
    return sorted(found)


def collect_upstream_mapping(source: Path) -> dict[str, tuple[Path, int]]:
    """Return {dest_rel_posix: (source_path, mode)} for all mirrored files."""
    mapping: dict[str, tuple[Path, int]] = {}

    frontend_files = list_tree_files(source, "frontend")
    if not frontend_files:
        fail(f"no frontend files found under {source / 'frontend'}")
    for rel in frontend_files:
        src = source / rel
        check_no_symlinks(src, source)
        if not src.is_file():
            fail(f"expected regular file at {src}")
        mode = 0o755 if (src.stat().st_mode & stat.S_IXUSR) else 0o644
        mapping[rel] = (src, mode)

    static_files = list_tree_files(source, "internal/serveui/static")
    if not static_files:
        fail(f"no static files found under {source / 'internal/serveui/static'}")
    for rel in static_files:
        src = source / rel
        check_no_symlinks(src, source)
        if not src.is_file():
            fail(f"expected regular file at {src}")
        dest_rel = "src/" + rel
        mapping[dest_rel] = (src, 0o644)

    for src_rel, dest_rel in SINGLE_FILES:
        src = source / src_rel
        if not os.path.lexists(src):
            fail(f"missing required upstream file: {src}")
        check_no_symlinks(src, source)
        if not src.is_file():
            fail(f"expected regular file at {src}")
        mapping[dest_rel] = (src, 0o644)

    return mapping


def transform_content(dest_rel: str, data: bytes) -> bytes:
    rules = ADAPTATIONS.get(dest_rel)
    if not rules:
        return data
    text = data.decode("utf-8")
    for old, new in rules:
        count = text.count(old)
        if count != 1:
            fail(
                f"expected exactly one occurrence of {old!r} in {dest_rel}, found {count}; "
                "update ADAPTATIONS in scripts/generate/sync_web.py"
            )
        text = text.replace(old, new, 1)
    return text.encode("utf-8")


def existing_managed_files(out_root: Path) -> set[str]:
    found: set[str] = set()
    for rel_root in ("frontend", "src/internal/serveui/static"):
        base = out_root / rel_root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
            for name in filenames:
                if name in IGNORED_FILES:
                    continue
                full = Path(dirpath) / name
                found.add(full.relative_to(out_root).as_posix())
    for _, dest_rel in SINGLE_FILES:
        if (out_root / dest_rel).is_file():
            found.add(dest_rel)
    return found


def write_atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def prune_empty_dirs(root: Path) -> None:
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p == root or p.name in IGNORED_DIRS:
            continue
        if not any(p.iterdir()):
            p.rmdir()


def mirror(
    source: Path,
    out_root: Path,
    check: bool,
) -> tuple[list[str], list[str], list[str]]:
    mapping = collect_upstream_mapping(source)
    existing = existing_managed_files(out_root)

    added: list[str] = []
    updated: list[str] = []
    removed: list[str] = []

    for dest_rel, (src_path, mode) in sorted(mapping.items()):
        data = transform_content(dest_rel, src_path.read_bytes())
        dest = out_root / dest_rel
        if not dest.is_file():
            added.append(dest_rel)
            if not check:
                write_atomic(dest, data, mode)
        else:
            cur_data = dest.read_bytes()
            cur_mode = stat.S_IMODE(dest.stat().st_mode)
            if cur_data != data or cur_mode != mode:
                updated.append(dest_rel)
                if not check:
                    write_atomic(dest, data, mode)

    for dest_rel in sorted(existing - set(mapping)):
        removed.append(dest_rel)
        if not check:
            (out_root / dest_rel).unlink(missing_ok=True)

    if not check:
        prune_empty_dirs(out_root / "frontend")
        prune_empty_dirs(out_root / "src/internal/serveui/static")

    return added, updated, removed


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
    return bool(stamps) and max(p.stat().st_mtime for p in stamps) >= newest_input


def ensure_local_deps(frontend: Path) -> None:
    if node_modules_fresh(frontend):
        return
    proc = subprocess.run(["npm", "--prefix", str(frontend), "ci"], check=False)
    if proc.returncode != 0:
        fail(f"`npm --prefix {frontend} ci` exited with status {proc.returncode}")
    (frontend / "node_modules/.term-llm-install-stamp").touch()


def run_local_build(out_root: Path, emoji_changed: bool) -> None:
    frontend = out_root / "frontend"
    ensure_local_deps(frontend)
    proc = subprocess.run(["npm", "--prefix", str(frontend), "run", "build"], check=False)
    if proc.returncode != 0:
        fail(f"`npm --prefix {frontend} run build` exited with status {proc.returncode}")
    if emoji_changed:
        emoji_gen = out_root / "scripts/generate/emoji_catalog.py"
        if emoji_gen.is_file():
            ep = subprocess.run([sys.executable, "-B", str(emoji_gen)], check=False)
            if ep.returncode != 0:
                fail(f"emoji_catalog.py exited with status {ep.returncode}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    default_source = Path(os.environ.get("GO_CHECKOUT") or DEFAULT_SOURCE)
    parser = argparse.ArgumentParser(
        description="Mirror upstream term-llm web UI sources into this repository and build via local Vite.",
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=str(default_source),
        help=f"Path to upstream Go term-llm checkout (default: $GO_CHECKOUT or {DEFAULT_SOURCE})",
    )
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="Mirror files only; do not install npm deps or run local Vite build.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify mirrored files (and generated assets unless --no-build) match SOURCE without writing.",
    )
    parser.add_argument(
        "--out-dir",
        default=str(REPO_ROOT),
        help="Repository root to mirror into (default: this checkout).",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    source = Path(args.source).resolve()
    out_root = Path(args.out_dir).resolve()
    if not (source / "frontend/package.json").is_file():
        fail(f"missing {source / 'frontend/package.json'}; pass a valid term-llm checkout")

    desc = describe_source(source)
    added, updated, removed = mirror(source, out_root, check=args.check)
    total_changes = len(added) + len(updated) + len(removed)

    if args.check:
        stale = False
        if total_changes:
            stale = True
            print(
                f"stale mirror vs term-llm {desc}: "
                f"{len(added)} added, {len(updated)} updated, {len(removed)} removed",
                file=sys.stderr,
            )
            for label, items in (("+", added), ("~", updated), ("-", removed)):
                for item in items[:20]:
                    print(f"  {label} {item}", file=sys.stderr)
                if len(items) > 20:
                    print(f"  ... and {len(items) - 20} more ({label})", file=sys.stderr)
        if not args.no_build:
            gen = out_root / "scripts/generate/web_assets.py"
            if gen.is_file():
                proc = subprocess.run(
                    [sys.executable, "-B", str(gen), "--check", "--out-dir", str(out_root)],
                    check=False,
                )
                if proc.returncode != 0:
                    stale = True
        if stale:
            return 1
        print(f"web mirror and embedded assets up to date with term-llm {desc}")
        return 0

    if total_changes:
        print(
            f"mirrored from term-llm {desc}: "
            f"{len(added)} added, {len(updated)} updated, {len(removed)} removed"
        )
    else:
        print(f"web mirror unchanged vs term-llm {desc}")

    if not args.no_build:
        emoji_changed = "src/internal/emoji/catalog.json" in (set(added) | set(updated))
        run_local_build(out_root, emoji_changed=emoji_changed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
