import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


with Lab(sys.argv[1]) as l:
    content = "Synthetic notes about a garden."
    l.run("fragments", "add", "fragments/demo/../escaped.md", "--content", content, ok=False)
    l.run("fragments", "add", "fragments/credentials/demo/note.md", "--content", content, ok=False)

    path = "fragments/credentials-demo/note.md"
    l.run("fragments", "add", path, stdin="", ok=False)
    l.run("fragments", "add", path, "--content", content)

    # Read the table directly: a blocked row could be hidden by the CLI's read filter.
    with closing(sqlite3.connect(l.path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT agent, path, content FROM memory_fragments").fetchall()
    assert rows == [("alpha", path, content)], rows
