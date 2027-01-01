"""Check that native jobs and sessions stores require exactly one schema marker."""

from contextlib import closing
import sqlite3
import stat
import sys

from stores_fixture import Lab


def check_marker(binary, kind, marker, case):
    with Lab(binary) as lab:
        assert stat.S_IMODE(lab.root.stat().st_mode) == 0o700
        lab.init(kind)
        assert stat.S_IMODE(lab.path.stat().st_mode) == 0o600
        baseline = lab.check(kind)
        assert baseline.returncode == 0, baseline.stderr

        with closing(sqlite3.connect(lab.path)) as db, db:
            if case == "missing table":
                db.execute(f"DROP TABLE {marker}")
            elif case == "missing row":
                db.execute(f"DELETE FROM {marker}")
            else:
                # Remove the singleton constraint to simulate an invalid DB
                # whose duplicate rows nevertheless agree on the version.
                db.execute(f"CREATE TABLE marker_copy AS SELECT id, version FROM {marker}")
                db.execute("INSERT INTO marker_copy SELECT id, version FROM marker_copy")
                db.execute(f"DROP TABLE {marker}")
                db.execute(f"ALTER TABLE marker_copy RENAME TO {marker}")

        result = lab.check(kind)
        assert result.returncode != 0, (kind, case, result.stdout, result.stderr)
        assert stat.S_IMODE(lab.path.stat().st_mode) == 0o600


if __name__ == "__main__":
    for kind, marker in (("jobs", "jobs_v2_schema_version"), ("sessions", "schema_version")):
        for case in ("missing table", "missing row", "duplicate row"):
            check_marker(sys.argv[1], kind, marker, case)
