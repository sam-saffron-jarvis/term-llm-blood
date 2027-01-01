import sqlite3
import struct
import sys
from contextlib import closing

from memory_fixture import Lab


def seed(db, fragment_id):
    vector = struct.pack("<8sI2d", b"tllmf64\x01", 2, 1.0, 0.0)
    with db:
        db.executemany(
            """INSERT INTO memory_embeddings
               (fragment_id, provider, model, dimensions, vector,
                search_prefix_0, search_tail_norm, search_vector_norm, embedded_at)
               VALUES (?, 'synthetic', ?, 2, ?, 1, 0, 1, '2020-01-01T00:00:00Z')""",
            [(fragment_id, model, vector) for model in ("local-a", "local-b")],
        )


def embeddings(db, fragment_id):
    return db.execute(
        "SELECT * FROM memory_embeddings WHERE fragment_id = ? ORDER BY provider, model",
        (fragment_id,),
    ).fetchall()


with Lab(sys.argv[1]) as l:
    path = "fragments/demo/stale.md"
    l.run("fragments", "add", path, "--content", "Original synthetic text")
    l.run("fragments", "add", path, "--content", "Unrelated synthetic text", agent="beta")

    with closing(sqlite3.connect(l.path)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        ids = dict(db.execute("SELECT agent, id FROM memory_fragments WHERE path = ?", (path,)))
        alpha, beta = ids["alpha"], ids["beta"]
        seed(db, alpha)
        seed(db, beta)
        control = embeddings(db, beta)
        assert len(embeddings(db, alpha)) == len(control) == 2

        updated = "Updated synthetic text"
        l.run("fragments", "update", path, "--content", updated)
        assert db.execute(
            "SELECT id, content FROM memory_fragments WHERE agent = 'alpha' AND path = ?",
            (path,),
        ).fetchone() == (alpha, updated)
        assert not embeddings(db, alpha), "update retained stale embeddings"
        assert embeddings(db, beta) == control, "update altered another agent's embeddings"

        seed(db, alpha)
        assert len(embeddings(db, alpha)) == 2
        l.run("fragments", "delete", path)
        assert db.execute("SELECT 1 FROM memory_fragments WHERE id = ?", (alpha,)).fetchone() is None
        assert not embeddings(db, alpha), "delete left orphan embeddings"
        assert embeddings(db, beta) == control, "delete altered another agent's embeddings"
