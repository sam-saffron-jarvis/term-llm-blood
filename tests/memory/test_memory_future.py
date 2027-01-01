import sqlite3
import sys
from contextlib import closing

from memory_fixture import Lab


FRAGMENT = "fragments/demo/a.md"
SCHEMA_VERSION = "SELECT value FROM memory_meta WHERE key = 'schema_version'"
FRAGMENT_CONTENT = "SELECT content FROM memory_fragments WHERE agent = ? AND path = ?"


def test_future(binary):
    with Lab(binary) as lab:
        lab.run("fragments", "add", FRAGMENT, "--content", "Original fragment")
        lab.run("fragments", "update", FRAGMENT, "--content", "Updated on v12")
        with closing(sqlite3.connect(lab.path)) as db, db:
            assert db.execute(SCHEMA_VERSION).fetchall() == [("12",)]
            assert db.execute(FRAGMENT_CONTENT, ("alpha", FRAGMENT)).fetchall() == [
                ("Updated on v12",)
            ]
            db.execute("UPDATE memory_meta SET value = '13' WHERE key = 'schema_version'")
        before = lab.path.read_bytes()

        lab.run("fragments", "update", FRAGMENT, "--content", "Must not be saved", ok=False)

        assert lab.path.read_bytes() == before, "refused v13 update changed the database file"
        with closing(sqlite3.connect(lab.path)) as db:
            assert db.execute(SCHEMA_VERSION).fetchall() == [("13",)]
            assert db.execute(FRAGMENT_CONTENT, ("alpha", FRAGMENT)).fetchall() == [
                ("Updated on v12",)
            ]


def test_unrelated(binary):
    with Lab(binary) as lab:
        with closing(sqlite3.connect(lab.path)) as db, db:
            db.execute("CREATE TABLE unrelated (value TEXT NOT NULL)")
            db.execute("INSERT INTO unrelated VALUES (?)", ("Keep this row",))
        before = lab.path.read_bytes()

        lab.run("fragments", "add", FRAGMENT, "--content", "Must not be saved", ok=False)

        assert lab.path.read_bytes() == before, "memory command changed an unrelated database file"
        with closing(sqlite3.connect(lab.path)) as db:
            assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("unrelated",)]
            assert db.execute("SELECT value FROM unrelated").fetchall() == [("Keep this row",)]


if __name__ == "__main__":
    test_future(sys.argv[1])
    test_unrelated(sys.argv[1])
