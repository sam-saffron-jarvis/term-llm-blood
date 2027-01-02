#!/usr/bin/env python3
"""CLI tests for `term-llm memory fragments sync` and `term-llm memory images list|search`."""
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path


def make_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(root)
    env["XDG_CONFIG_HOME"] = str(root / "config")
    env["XDG_DATA_HOME"] = str(root / "data")
    env["XDG_CACHE_HOME"] = str(root / "cache")
    env.pop("TERM_LLM_CONFIG", None)
    env.pop("TERM_LLM_MEMORY_DB", None)
    return env


def run_cli(binary: str, root: Path, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        [binary] + args,
        env=make_env(root),
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_fragments_sync(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mem_db = root / "memory.db"
        sync_dir = root / "frags"
        (sync_dir / "prefs").mkdir(parents=True)
        (sync_dir / "prefs" / "editor.md").write_text("Prefer Neovim with LSP.\n", encoding="utf-8")
        (sync_dir / "prefs" / "empty.md").write_text("   \n\t\n", encoding="utf-8")
        (sync_dir / "prefs" / "ignore.txt").write_text("Not markdown", encoding="utf-8")
        (sync_dir / "project.md").write_text("Porting term-llm to Blood.\n", encoding="utf-8")

        # Linked folders are not followed: not out of the tree, and not in a loop.
        outside = root / "outside"
        outside.mkdir()
        (outside / "private.md").write_text("Not part of the synced folder.\n", encoding="utf-8")
        (sync_dir / "linked").symlink_to(outside, target_is_directory=True)
        (sync_dir / "loop").symlink_to(sync_dir, target_is_directory=True)

        # 1. Missing required flags fail cleanly.
        r = run_cli(binary, root, ["memory", "fragments", "sync", "--db", str(mem_db), "--dir", str(sync_dir)])
        assert r.returncode != 0 and "--agent is required" in r.stderr, r.stderr
        r = run_cli(binary, root, ["memory", "fragments", "sync", "--db", str(mem_db), "--agent", "jarvis"])
        assert r.returncode != 0 and "--dir is required" in r.stderr, r.stderr

        # 2. Dry run previews creation without writing DB rows.
        r = run_cli(
            binary, root,
            ["memory", "fragments", "sync", "--db", str(mem_db), "--agent", "jarvis", "--dir", str(sync_dir), "--dry-run"],
        )
        assert r.returncode == 0, f"dry-run failed: {r.stderr}\n{r.stdout}"
        assert "would create: fragments/prefs/editor.md" in r.stdout, r.stdout
        assert "would create: fragments/project.md" in r.stdout, r.stdout
        assert "dry-run complete: 2 created, 0 updated, 1 skipped, 0 errors" in r.stdout, r.stdout
        if mem_db.exists():
            conn = sqlite3.connect(str(mem_db))
            n = conn.execute("SELECT COUNT(*) FROM memory_fragments").fetchone()[0]
            conn.close()
            assert n == 0, f"dry-run wrote {n} fragments"

        # 3. Real sync creates 2, skips 1 empty, ignores .txt.
        r = run_cli(
            binary, root,
            ["memory", "fragments", "sync", "--db", str(mem_db), "--agent", "jarvis", "--dir", str(sync_dir)],
        )
        assert r.returncode == 0, f"sync failed: {r.stderr}\n{r.stdout}"
        assert "created: fragments/prefs/editor.md" in r.stdout, r.stdout
        assert "created: fragments/project.md" in r.stdout, r.stdout
        assert "sync complete: 2 created, 0 updated, 1 skipped, 0 errors" in r.stdout, r.stdout

        conn = sqlite3.connect(str(mem_db))
        rows = conn.execute("SELECT path, source, content FROM memory_fragments ORDER BY path").fetchall()
        conn.close()
        assert rows == [
            ("fragments/prefs/editor.md", "sync", "Prefer Neovim with LSP.\n"),
            ("fragments/project.md", "sync", "Porting term-llm to Blood.\n"),
        ], rows

        # 4. Modify one file and re-sync: 0 created, 1 updated, 2 skipped (unchanged + empty).
        (sync_dir / "project.md").write_text("Porting term-llm to Blood v0.0.30.\n", encoding="utf-8")
        r = run_cli(
            binary, root,
            ["memory", "fragments", "sync", "--db", str(mem_db), "--agent", "jarvis", "--dir", str(sync_dir)],
        )
        assert r.returncode == 0, r.stderr
        assert "updated: fragments/project.md" in r.stdout, r.stdout
        assert "sync complete: 0 created, 1 updated, 2 skipped, 0 errors" in r.stdout, r.stdout


def test_images_list_and_search(binary: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        mem_db = root / "memory.db"

        # Empty list prints "No images found."
        r = run_cli(binary, root, ["memory", "images", "list", "--db", str(mem_db)])
        assert r.returncode == 0, r.stderr
        assert "No images found." in r.stdout, r.stdout

        # Initialize DB schema via a real write command, then seed generated_images + FTS rows.
        init_res = run_cli(binary, root, ["memory", "fragments", "add", "--db", str(mem_db), "--agent", "jarvis", "init.md", "--content", "init"])
        assert init_res.returncode == 0, init_res.stderr
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        t_old = (now_utc - datetime.timedelta(hours=3)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        t_new = (now_utc - datetime.timedelta(minutes=5)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = sqlite3.connect(str(mem_db))
        conn.execute(
            """INSERT INTO generated_images(id, agent, session_id, prompt, output_path, mime_type, provider, width, height, file_size, created_at)
               VALUES('img1', 'jarvis', 's1', 'watercolor painting of Sydney Opera House at sunset', '/tmp/sydney.png', 'image/png', 'gemini', 1024, 768, 204800, ?)""",
            (t_old,),
        )
        conn.execute(
            """INSERT INTO generated_images_fts(rowid, prompt, output_path)
               SELECT rowid, prompt, output_path FROM generated_images WHERE id = 'img1'"""
        )
        conn.execute(
            """INSERT INTO generated_images(id, agent, session_id, prompt, output_path, mime_type, provider, width, height, file_size, created_at)
               VALUES('img2', 'other', 's2', 'minimalist logo for a Rust and Blood compiler', '/tmp/logo.png', 'image/png', 'openai', 512, 512, 4096, ?)""",
            (t_new,),
        )
        conn.execute(
            """INSERT INTO generated_images_fts(rowid, prompt, output_path)
               SELECT rowid, prompt, output_path FROM generated_images WHERE id = 'img2'"""
        )
        conn.commit()
        conn.close()

        # List all (newest first) in text and JSON.
        r = run_cli(binary, root, ["memory", "images", "list", "--db", str(mem_db)])
        assert r.returncode == 0, r.stderr
        assert "/tmp/logo.png (4.0 KB) 512x512  openai" in r.stdout, r.stdout
        assert "/tmp/sydney.png (200.0 KB) 1024x768  gemini" in r.stdout, r.stdout
        assert r.stdout.index("/tmp/logo.png") < r.stdout.index("/tmp/sydney.png"), "must be newest first"

        # Agent filter + JSON output.
        r = run_cli(binary, root, ["memory", "images", "list", "--db", str(mem_db), "--agent", "jarvis", "--json"])
        assert r.returncode == 0, r.stderr
        data = json.loads(r.stdout)
        assert len(data) == 1 and data[0]["id"] == "img1" and data[0]["width"] == 1024, data

        # Pagination via --limit and --offset.
        r = run_cli(binary, root, ["memory", "images", "list", "--db", str(mem_db), "--limit", "1", "--offset", "1", "--json"])
        assert r.returncode == 0, r.stderr
        data = json.loads(r.stdout)
        assert len(data) == 1 and data[0]["id"] == "img1", data

        # FTS search by prompt.
        r = run_cli(binary, root, ["memory", "images", "search", "--db", str(mem_db), "Sydney", "Opera", "--json"])
        assert r.returncode == 0, r.stderr
        data = json.loads(r.stdout)
        assert len(data) == 1 and data[0]["id"] == "img1", data

        # Agent-filtered FTS search with no match.
        r = run_cli(binary, root, ["memory", "images", "search", "--db", str(mem_db), "--agent", "other", "Sydney"])
        assert r.returncode == 0, r.stderr
        assert "No images found." in r.stdout, r.stdout


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else str(Path("./term-llm").resolve())
    test_fragments_sync(binary)
    test_images_list_and_search(binary)
    print("ok: test_memory_fragments_sync_and_images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
