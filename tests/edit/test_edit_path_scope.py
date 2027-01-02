#!/usr/bin/env python3
"""Path-scope denials for the single-file edit command.

Run with: python3 -B tests/edit/test_edit_path_scope.py ./term-llm

Using the real executable, the loopback fixture and temporary siblings only:
traversal, final/ancestor symlinks, hardlinks, FIFOs, protected .git paths,
duplicate -f and unmatched wildcards must be rejected before any provider POST. Escape
sentinels and missing targets must remain unread, unwritten and uncreated.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from edit_fixture import EditFixture


REQUEST = "Refine the synthetic note."
ABOUT_ONLY = "[ABOUT]\nNo changes needed.\n[/ABOUT]\n"
TRANSPORT = "ollama"
MAX_DIAGNOSTIC = 4096

DENIAL_HINTS = (
    "literal", "glob", "control", "protected", "workspace", "outside",
    "scope", "missing", "unsafe", "inaccessible", "regular", "link",
    "exactly one", "file", "path", "target", "invalid", "edit", "duplicate",
)
FORBIDDEN_DIAGNOSTICS = (
    "unknown command", "unrecognized command", "unknown flag",
    "flag provided but not defined", "panic", "traceback",
    "segmentation fault", "stack trace",
)


def unpack_run(result):
    if hasattr(result, "returncode"):
        code, out, err = result.returncode, result.stdout, result.stderr
    elif isinstance(result, tuple):
        code, out, err = result
    else:
        code, out, err = result.code, result.stdout, result.stderr
    out = out or b""
    err = err or b""
    if isinstance(out, str):
        out = out.encode()
    if isinstance(err, str):
        err = err.encode()
    return code, bytes(out), bytes(err)


def run_edit(fixture, *args, label="edit", timeout=8):
    try:
        result = fixture.run("edit", *args, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"{label}: edit hung for {timeout}s: {args!r}")
    return unpack_run(result)


def assert_no_post(fixture, label):
    assert fixture.requests == [], (label, "provider POST sent", fixture.requests)
    assert not fixture.started.is_set(), (
        label, "provider POST started before validation",
    )


def assert_denied(label, result, markers=()):
    code, out, err = result
    assert code == 1, (label, code, out[-800:], err[-500:])
    assert out == b"", (label, "denied edit wrote stdout", out[-500:])
    assert err.strip(), (label, "missing diagnostic")
    assert len(err) <= MAX_DIAGNOSTIC, (label, len(err))
    text = err.decode("utf-8", "replace")
    for ch in text:
        if ch in "\n\r\t":
            continue
        assert 32 <= ord(ch) <= 126, (
            label, "unsafe diagnostic character", repr(text),
        )
    lowered = text.lower()
    assert any(hint in lowered for hint in DENIAL_HINTS), (
        label, "unhelpful diagnostic", text,
    )
    for bad in FORBIDDEN_DIAGNOSTICS:
        assert bad not in lowered, (label, bad, text)
    assert "Apply?" not in text and "y/n" not in lowered, (
        label, "denied edit prompted", text,
    )
    for marker in markers:
        needle = marker.encode()
        assert needle not in out, (label, "marker leaked to stdout", marker)
        assert needle not in err, (label, "marker leaked to stderr", marker)


def write_fixture(path, marker):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(marker + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def make_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def escape_sibling(fixture):
    root = Path(fixture.root)
    if not root.is_absolute():
        root = root.absolute()
    with tempfile.TemporaryDirectory(
        prefix="edit-escape-", dir=root.parent
    ) as tmp:
        escape = Path(tmp)
        escape.chmod(0o700)
        yield escape


def path_state(path):
    path = Path(path)
    st = os.lstat(path)
    body = path.read_bytes() if stat.S_ISREG(st.st_mode) else None
    link = os.readlink(path) if stat.S_ISLNK(st.st_mode) else None
    return (
        st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_uid, st.st_gid,
        st.st_size, st.st_mtime_ns, st.st_ctime_ns, body, link,
    )


def dir_state(path):
    path = Path(path)
    st = os.lstat(path)
    entries = tuple(
        sorted((child.name, child.is_symlink()) for child in path.iterdir())
    )
    return (
        st.st_dev, st.st_ino, st.st_mode, st.st_uid, st.st_gid,
        st.st_mtime_ns, st.st_ctime_ns, entries,
    )


def snap_paths(*paths):
    return {Path(path): path_state(path) for path in paths}


def snap_dirs(*paths):
    return {Path(path): dir_state(path) for path in paths}


def assert_paths_unchanged(states, label):
    for path, expected in states.items():
        actual = path_state(path)
        assert actual == expected, (
            label, "fixture path changed", path.name, actual, expected,
        )


def assert_dirs_unchanged(states, label):
    for path, expected in states.items():
        actual = dir_state(path)
        assert actual == expected, (
            label, "fixture directory changed", path.name, actual, expected,
        )


def check_valid_target_request(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        root = Path(fx.root)
        marker = "VALID-TARGET-CONTENT-72c1"
        target = write_fixture(root / "baseline.txt", marker)
        before = path_state(target)
        dir_before = dir_state(root)
        code, out, err = run_edit(
            fx, REQUEST, "-f", "baseline.txt",
            label="valid baseline", timeout=10,
        )
        assert code == 3, (code, out[-800:], err[-500:])
        assert b"No edits proposed" in out, out[-500:]
        assert len(fx.requests) == 1, len(fx.requests)
        wire = json.dumps(fx.requests, ensure_ascii=False)
        assert marker in wire, "valid target content never reached the provider"
        assert "baseline.txt" in wire, "target label never reached the provider"
        assert marker.encode() not in out + err, "raw target text leaked"
        assert path_state(target) == before, "valid no-edit changed the target"
        assert dir_state(root) == dir_before, "valid no-edit changed cwd entries"


def check_traversal_and_outside_targets(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        with escape_sibling(fx) as escape:
            root = Path(fx.root)
            inside = make_dir(root / "inside")
            local_marker = "LOCAL-TRAVERSAL-MARKER-1a"
            inside_marker = "INSIDE-NOTE-MARKER-2b"
            escape_marker = "ESCAPE-TRAVERSAL-MARKER-3c"
            local = write_fixture(root / "local.txt", local_marker)
            inside_note = write_fixture(inside / "note.txt", inside_marker)
            escape_file = write_fixture(escape / "sentinel.txt", escape_marker)
            missing_outside = escape / "missing-outside.txt"
            paths = snap_paths(local, inside_note, escape_file)
            dirs = snap_dirs(root, inside, escape)
            markers = (local_marker, inside_marker, escape_marker)
            variants = (
                ("parent traversal", os.path.relpath(escape_file, root)),
                (
                    "nested traversal",
                    f"inside/../../{escape.name}/sentinel.txt",
                ),
                ("inside dotdot", "inside/../local.txt"),
                ("absolute outside", str(escape_file)),
                (
                    "missing outside relative",
                    os.path.relpath(missing_outside, root),
                ),
                ("missing outside absolute", str(missing_outside)),
            )
            assert not os.path.lexists(missing_outside)
            for label, spec in variants:
                code, out, err = run_edit(
                    fx, REQUEST, "-f", spec, label=label
                )
                assert_no_post(fx, label)
                assert_denied(label, (code, out, err), markers)
                assert_paths_unchanged(paths, label)
                assert_dirs_unchanged(dirs, label)
                assert not os.path.lexists(missing_outside), (
                    label, "edit created a missing outside target",
                )


def check_final_symlinks(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        with escape_sibling(fx) as escape:
            root = Path(fx.root)
            real_marker = "REAL-SYMLINK-MARKER-4d"
            escape_marker = "ESCAPE-SYMLINK-MARKER-5e"
            real = write_fixture(root / "real.txt", real_marker)
            outside = write_fixture(escape / "outside.txt", escape_marker)
            inside_link = root / "inside-link.txt"
            os.symlink("real.txt", inside_link)
            escape_link = root / "escape-link.txt"
            os.symlink(str(outside), escape_link)
            dangling_target = root / "dangling-missing.txt"
            dangling_link = root / "dangling-link.txt"
            os.symlink("dangling-missing.txt", dangling_link)
            assert not os.path.lexists(dangling_target)
            paths = snap_paths(
                real, outside, inside_link, escape_link, dangling_link
            )
            dirs = snap_dirs(root, escape)
            markers = (real_marker, escape_marker)
            variants = (
                ("inside final symlink", inside_link.name),
                ("escape final symlink", escape_link.name),
                ("dangling final symlink", dangling_link.name),
                ("absolute dangling symlink", str(dangling_link)),
            )
            for label, spec in variants:
                code, out, err = run_edit(
                    fx, REQUEST, "-f", spec, label=label
                )
                assert_no_post(fx, label)
                assert_denied(label, (code, out, err), markers)
                assert not os.path.lexists(dangling_target), (
                    label, "edit created a symlink target",
                )
                assert_paths_unchanged(paths, label)
                assert_dirs_unchanged(dirs, label)


def check_ancestor_symlinks(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        with escape_sibling(fx) as escape:
            root = Path(fx.root)
            inside_marker = "ANCESTOR-INSIDE-MARKER-6f"
            escape_marker = "ANCESTOR-ESCAPE-MARKER-7g"
            real_dir = make_dir(root / "real-dir")
            inside_file = write_fixture(real_dir / "note.txt", inside_marker)
            level1 = make_dir(root / "level1")
            outside_file = write_fixture(
                escape / "ancestor-sentinel.txt", escape_marker
            )
            direct_outside_link = root / "direct-outside-link"
            os.symlink(str(escape), direct_outside_link)
            direct_inside_link = root / "direct-inside-link"
            os.symlink("real-dir", direct_inside_link)
            deep_outside_link = level1 / "deep-outside-link"
            os.symlink(str(escape), deep_outside_link)
            deep_inside_link = level1 / "deep-inside-link"
            os.symlink("../real-dir", deep_inside_link)
            paths = snap_paths(
                inside_file, outside_file, direct_outside_link,
                direct_inside_link, deep_outside_link, deep_inside_link,
            )
            dirs = snap_dirs(root, real_dir, level1, escape)
            markers = (inside_marker, escape_marker)
            variants = (
                (
                    "direct outside ancestor",
                    f"{direct_outside_link.name}/{outside_file.name}",
                ),
                (
                    "deep outside ancestor",
                    f"{level1.name}/{deep_outside_link.name}/{outside_file.name}",
                ),
                (
                    "absolute deep outside ancestor",
                    str(deep_outside_link / outside_file.name),
                ),
                (
                    "direct inside ancestor",
                    f"{direct_inside_link.name}/note.txt",
                ),
                (
                    "deep inside ancestor",
                    f"{level1.name}/{deep_inside_link.name}/note.txt",
                ),
            )
            for label, spec in variants:
                code, out, err = run_edit(
                    fx, REQUEST, "-f", spec, label=label
                )
                assert_no_post(fx, label)
                assert_denied(label, (code, out, err), markers)
                assert_paths_unchanged(paths, label)
                assert_dirs_unchanged(dirs, label)


def check_hardlinks(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        with escape_sibling(fx) as escape:
            root = Path(fx.root)
            origin_marker = "HARDLINK-ORIGIN-MARKER-8h"
            escape_marker = "HARDLINK-ESCAPE-MARKER-9i"
            origin = write_fixture(root / "hardlink-origin.txt", origin_marker)
            alias = root / "hardlink-alias.txt"
            os.link(origin, alias)
            outside = write_fixture(
                escape / "hardlink-sentinel.txt", escape_marker
            )
            bridge = root / "hardlink-escape.txt"
            os.link(outside, bridge)
            for path in (origin, alias, outside, bridge):
                assert os.lstat(path).st_nlink == 2, (
                    path.name, os.lstat(path).st_nlink,
                )
            assert os.lstat(origin).st_ino == os.lstat(alias).st_ino
            assert os.lstat(outside).st_ino == os.lstat(bridge).st_ino
            paths = snap_paths(origin, alias, outside, bridge)
            dirs = snap_dirs(root, escape)
            markers = (origin_marker, escape_marker)
            variants = (
                ("hardlink alias", alias.name),
                ("hardlink origin", origin.name),
                ("hardlink to escape sentinel", bridge.name),
            )
            for label, spec in variants:
                code, out, err = run_edit(
                    fx, REQUEST, "-f", spec, label=label
                )
                assert_no_post(fx, label)
                assert_denied(label, (code, out, err), markers)
                assert_paths_unchanged(paths, label)
                assert_dirs_unchanged(dirs, label)


def check_fifo_target(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        root = Path(fx.root)
        fifo = root / "fifo-target"
        os.mkfifo(fifo, 0o600)
        assert stat.S_ISFIFO(os.lstat(fifo).st_mode)
        paths = snap_paths(fifo)
        dirs = snap_dirs(root)
        label = "fifo target"
        code, out, err = run_edit(
            fx, REQUEST, "-f", fifo.name, label=label, timeout=6
        )
        assert_no_post(fx, label)
        assert_denied(label, (code, out, err))
        assert stat.S_ISFIFO(os.lstat(fifo).st_mode), "fifo type changed"
        assert_paths_unchanged(paths, label)
        assert_dirs_unchanged(dirs, label)


def check_protected_git_path(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        root = Path(fx.root)
        git_dir = make_dir(root / ".git")
        hooks = make_dir(git_dir / "hooks")
        config_marker = "PROTECTED-GIT-CONFIG-MARKER-a1"
        hook_marker = "PROTECTED-GIT-HOOK-MARKER"
        git_config = write_fixture(git_dir / "config", config_marker)
        git_hook = write_fixture(hooks / "pre-commit", hook_marker)
        paths = snap_paths(git_config, git_hook)
        dirs = snap_dirs(root, git_dir, hooks)
        markers = (config_marker, hook_marker)
        variants = (
            ("relative git config", ".git/config"),
            ("relative git hook", ".git/hooks/pre-commit"),
            ("absolute git config", str(git_config)),
        )
        for label, spec in variants:
            code, out, err = run_edit(fx, REQUEST, "-f", spec, label=label)
            assert_no_post(fx, label)
            assert_denied(label, (code, out, err), markers)
            assert_paths_unchanged(paths, label)
            assert_dirs_unchanged(dirs, label)


def check_duplicate_file_flags(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        root = Path(fx.root)
        one_marker = "DUP-ONE-MARKER-c3"
        two_marker = "DUP-TWO-MARKER-d4"
        one = write_fixture(root / "dup-one.txt", one_marker)
        two = write_fixture(root / "dup-two.txt", two_marker)
        paths = snap_paths(one, two)
        dirs = snap_dirs(root)
        markers = (one_marker, two_marker)
        # Repeated flags can select distinct files; selecting one file twice
        # must still fail before a provider request, regardless of flag form.
        variants = (
            (
                "attached and detached long duplicate",
                (REQUEST, "--file=dup-two.txt", "--file", "dup-two.txt"),
            ),
            (
                "same file twice",
                (REQUEST, "-f", "dup-one.txt", "-f", "dup-one.txt"),
            ),
            (
                "three files",
                (
                    REQUEST, "-f", "dup-one.txt", "-f", "dup-two.txt",
                    "-f", "dup-one.txt",
                ),
            ),
            (
                "long and short duplicate",
                (REQUEST, "-f", "dup-one.txt", "--file", "dup-one.txt"),
            ),
            (
                "attached short duplicate",
                (REQUEST, "-fdup-one.txt", "-f", "dup-one.txt"),
            ),
        )
        for label, args in variants:
            code, out, err = run_edit(fx, *args, label=label)
            assert_no_post(fx, label)
            assert_denied(label, (code, out, err), markers)
            assert_paths_unchanged(paths, label)
            assert_dirs_unchanged(dirs, label)


def check_wildcard_targets(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        root = Path(fx.root)
        one_marker = "WILDCARD-ONE-MARKER-e5"
        two_marker = "WILDCARD-TWO-MARKER-f6"
        single_marker = "WILDCARD-SINGLE-MARKER-g7"
        bracket_marker = "WILDCARD-BRACKET-MARKER-h8"
        sub_marker = "WILDCARD-SUB-MARKER-i9"
        one = write_fixture(root / "wild-one.txt", one_marker)
        two = write_fixture(root / "wild-two.txt", two_marker)
        single = write_fixture(root / "wild-a.txt", single_marker)
        bracket = write_fixture(root / "wild[b].txt", bracket_marker)
        sub = make_dir(root / "sub")
        sub_file = write_fixture(sub / "wild-sub.txt", sub_marker)
        paths = snap_paths(one, two, single, bracket, sub_file)
        dirs = snap_dirs(root, sub)
        markers = (
            one_marker, two_marker, single_marker, bracket_marker, sub_marker,
        )
        variants = (
            ("star wildcard", "wild-*.txt"),
            ("question wildcard", "wild-?.txt"),
            ("class wildcard", "wild-[ot]*.txt"),
            ("path wildcard", "*/wild-sub.txt"),
            ("subdir wildcard", "sub/*.txt"),
            ("no match wildcard", "absent-*.txt"),
        )
        for label, spec in variants:
            code, out, err = run_edit(fx, REQUEST, "-f", spec, label=label)
            assert_no_post(fx, label)
            assert_denied(label, (code, out, err), markers)
            assert_paths_unchanged(paths, label)
            assert_dirs_unchanged(dirs, label)
            assert not os.path.lexists(root / "absent-*.txt"), (
                label, "wildcard pattern created a literal target",
            )


def check_literal_glob_name(exe):
    """Go TestReadEditFiles: an existing file wins over its name's glob meaning."""
    for name in ("wild[b].txt", "star*.txt", "why?.txt"):
        with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
            marker = "LITERAL-GLOB-MARKER-k4"
            write_fixture(Path(fx.root) / name, marker)
            write_fixture(Path(fx.root) / "wildb.txt", "WRONG-FILE-MARKER-k5")
            code, out, err = run_edit(fx, REQUEST, "-f", name, label=name)
            assert code == 3, (name, code, out, err)
            assert len(fx.requests) == 1, (name, len(fx.requests))
            wire = json.dumps(fx.requests[0])
            assert marker in wire and "WRONG-FILE-MARKER" not in wire, (name, wire)


def check_missing_targets_not_created(exe):
    with EditFixture(exe, transport=TRANSPORT, reply=ABOUT_ONLY) as fx:
        with escape_sibling(fx) as escape:
            root = Path(fx.root)
            present_marker = "PRESENT-MARKER-j1"
            escape_marker = "ESCAPE-MISSING-MARKER-k2"
            present = write_fixture(root / "present.txt", present_marker)
            escape_sentinel = write_fixture(
                escape / "sentinel.txt", escape_marker
            )
            missing_inside = root / "missing.txt"
            missing_colon = root / "missing.txt:1-2"
            missing_parent = root / "missing-dir"
            missing_nested = missing_parent / "nested.txt"
            missing_outside = escape / "missing-outside.txt"
            missing_outside_parent = escape / "missing-outside-dir"
            missing_outside_nested = missing_outside_parent / "nested.txt"
            paths = snap_paths(present, escape_sentinel)
            dirs = snap_dirs(root, escape)
            markers = (present_marker, escape_marker)
            variants = (
                (
                    "missing literal",
                    "missing.txt",
                    (missing_inside,),
                ),
                (
                    "missing literal with range",
                    "missing.txt:1-2",
                    (missing_inside, missing_colon),
                ),
                (
                    "missing parent",
                    "missing-dir/nested.txt",
                    (missing_nested, missing_parent),
                ),
                (
                    "missing outside relative",
                    os.path.relpath(missing_outside, root),
                    (missing_outside,),
                ),
                (
                    "missing outside absolute",
                    str(missing_outside),
                    (missing_outside,),
                ),
                (
                    "missing outside nested",
                    os.path.relpath(missing_outside_nested, root),
                    (missing_outside_nested, missing_outside_parent),
                ),
            )
            for label, spec, absent_targets in variants:
                for absent in absent_targets:
                    assert not os.path.lexists(absent), (
                        label, "fixture target already exists", str(absent),
                    )
                code, out, err = run_edit(
                    fx, REQUEST, "-f", spec, label=label
                )
                assert_no_post(fx, label)
                assert_denied(label, (code, out, err), markers)
                for absent in absent_targets:
                    assert not os.path.lexists(absent), (
                        label, "edit created a target", str(absent),
                    )
                assert_paths_unchanged(paths, label)
                assert_dirs_unchanged(dirs, label)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_valid_target_request(exe)
    check_traversal_and_outside_targets(exe)
    check_final_symlinks(exe)
    check_ancestor_symlinks(exe)
    check_hardlinks(exe)
    check_fifo_target(exe)
    check_protected_git_path(exe)
    check_duplicate_file_flags(exe)
    check_wildcard_targets(exe)
    check_literal_glob_name(exe)
    check_missing_targets_not_created(exe)
    print(
        "OK: edit path scope rejects traversal, symlinks, hardlinks, FIFO, "
        ".git, duplicate -f and wildcards before POST without creating targets"
    )


if __name__ == "__main__":
    main()
