import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from pathlib import Path

from memory_fixture import Lab


binary = Path(sys.argv[1]).resolve()
with Lab(sys.argv[1]) as l:
    env = {"LC_ALL": "C", "PATH": str(l.root)}
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        directory = l.root / key
        directory.mkdir()
        env[key] = str(directory)
    base = [str(binary), "memory", "--db", str(l.path), "--agent", "alpha",
            "fragments", "add"]
    opts = dict(cwd=l.root, env=env, text=True, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
    sentinel, path = "fragments/demo/sentinel.md", "fragments/demo/race.md"
    seed = subprocess.run(base + [sentinel], input="sentinelquartz\n", timeout=15, **opts)
    assert seed.returncode == 0, seed

    tokens = ("racecobalt", "racezircon")
    with ExitStack() as stack:
        children = []
        for _ in tokens:
            child = stack.enter_context(subprocess.Popen(base + [path], stdin=subprocess.PIPE, **opts))
            stack.callback(lambda p=child: p.kill() if p.poll() is None else None)
            children.append(child)
        # Start both processes before either receives the complete fragment.
        for child, token in zip(children, tokens):
            child.stdin.write(token + "\n")
        for child in children:
            child.stdin.close()
            child.stdin = None
        results = [child.communicate(timeout=15) for child in children]
        codes = [child.returncode for child in children]
    assert codes.count(0) == 1 and all(code >= 0 for code in codes), (codes, results)
    winner = codes.index(0)

    with closing(sqlite3.connect(l.path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT rowid, agent, path, content FROM memory_fragments ORDER BY path").fetchall()
        assert [(agent, name, content) for _, agent, name, content in rows] == [
            ("alpha", path, tokens[winner] + "\n"), ("alpha", sentinel, "sentinelquartz\n"),
        ], rows
        for token, expected in ((tokens[winner], [(rows[0][0],)]),
                                (tokens[1 - winner], []),
                                ("sentinelquartz", [(rows[1][0],)])):
            matches = db.execute("SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?",
                                 (token,)).fetchall()
            assert matches == expected, (token, matches, expected)
